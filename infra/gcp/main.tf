resource "google_project_service" "apis" {
  for_each           = local.services
  service            = each.key
  disable_on_destroy = false
}
resource "google_compute_network" "main" {
  name                    = "${var.prefix}-vpc"
  auto_create_subnetworks = false
  depends_on              = [google_project_service.apis]
}
resource "google_compute_subnetwork" "main" {
  name                     = "${var.prefix}-subnet"
  network                  = google_compute_network.main.id
  ip_cidr_range            = "10.48.0.0/24"
  private_ip_google_access = true
  secondary_ip_range {
    range_name    = "pods"
    ip_cidr_range = "10.49.0.0/16"
  }
  secondary_ip_range {
    range_name    = "services"
    ip_cidr_range = "10.50.0.0/20"
  }
}
resource "google_compute_router" "main" {
  name    = "${var.prefix}-router"
  network = google_compute_network.main.id
}
resource "google_compute_router_nat" "main" {
  name                               = "${var.prefix}-nat"
  router                             = google_compute_router.main.name
  nat_ip_allocate_option             = "AUTO_ONLY"
  source_subnetwork_ip_ranges_to_nat = "ALL_SUBNETWORKS_ALL_IP_RANGES"
}
resource "google_service_account" "node" {
  account_id = "${var.prefix}-node"
  depends_on = [google_project_service.apis]
}
resource "google_project_iam_member" "node" {
  for_each = toset(["roles/logging.logWriter", "roles/monitoring.metricWriter", "roles/monitoring.viewer", "roles/artifactregistry.reader", "roles/container.defaultNodeServiceAccount"])
  project  = var.project_id
  role     = each.key
  member   = "serviceAccount:${google_service_account.node.email}"
}
resource "google_container_cluster" "main" {
  name                     = var.prefix
  location                 = var.zone
  network                  = google_compute_network.main.id
  subnetwork               = google_compute_subnetwork.main.id
  remove_default_node_pool = true
  initial_node_count       = 1
  deletion_protection      = var.deletion_protection
  networking_mode          = "VPC_NATIVE"
  resource_labels          = local.labels
  release_channel { channel = "REGULAR" }
  ip_allocation_policy {
    cluster_secondary_range_name  = "pods"
    services_secondary_range_name = "services"
  }
  private_cluster_config {
    enable_private_nodes    = true
    enable_private_endpoint = false
    master_ipv4_cidr_block  = "172.16.0.0/28"
  }
  master_authorized_networks_config {
    cidr_blocks {
      cidr_block   = var.admin_cidr
      display_name = "operator"
    }
  }
  workload_identity_config { workload_pool = "${var.project_id}.svc.id.goog" }
  logging_config {
    enable_components = ["SYSTEM_COMPONENTS", "WORKLOADS"]
  }
  monitoring_config { enable_components = ["SYSTEM_COMPONENTS"] }
  depends_on = [google_project_iam_member.node, google_compute_router_nat.main]
}
resource "google_container_node_pool" "main" {
  name       = "api-pool"
  location   = var.zone
  cluster    = google_container_cluster.main.name
  node_count = 1
  management {
    auto_repair  = true
    auto_upgrade = true
  }
  node_config {
    machine_type    = "e2-standard-2"
    disk_type       = "pd-balanced"
    disk_size_gb    = 50
    image_type      = "COS_CONTAINERD"
    service_account = google_service_account.node.email
    oauth_scopes    = ["https://www.googleapis.com/auth/cloud-platform"]
    labels          = local.labels
    metadata        = { disable-legacy-endpoints = "true" }
    workload_metadata_config { mode = "GKE_METADATA" }
    shielded_instance_config {
      enable_secure_boot          = true
      enable_integrity_monitoring = true
    }
  }
}
resource "google_artifact_registry_repository" "images" {
  location      = var.region
  repository_id = var.prefix
  format        = "DOCKER"
  depends_on    = [google_project_service.apis]
}
resource "google_compute_global_address" "api" {
  name       = "${var.prefix}-api"
  depends_on = [google_project_service.apis]
}
resource "google_secret_manager_secret" "secrets" {
  for_each  = toset(["db-password", "api-token"])
  secret_id = "${var.prefix}-${each.key}"
  replication {
    auto {}
  }
  labels     = local.labels
  depends_on = [google_project_service.apis]
}
resource "google_storage_bucket" "reports" {
  name                        = "${var.project_id}-${var.prefix}-reports"
  location                    = var.region
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false
  labels                      = local.labels
  lifecycle_rule {
    condition { age = 30 }
    action { type = "Delete" }
  }
  depends_on = [google_project_service.apis]
}
resource "google_service_account" "db" {
  account_id = "${var.prefix}-db"
  depends_on = [google_project_service.apis]
}
resource "google_secret_manager_secret_iam_member" "db" {
  secret_id = google_secret_manager_secret.secrets["db-password"].id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.db.email}"
}
resource "google_storage_bucket_iam_member" "backup" {
  bucket = google_storage_bucket.reports.name
  role   = "roles/storage.objectCreator"
  member = "serviceAccount:${google_service_account.db.email}"
}
resource "google_compute_disk" "data" {
  name       = "${var.prefix}-pgdata"
  type       = "pd-balanced"
  size       = 20
  labels     = local.labels
  depends_on = [google_project_service.apis]
}
resource "google_compute_instance" "db" {
  name                = "${var.prefix}-postgres"
  machine_type        = "e2-small"
  tags                = ["${var.prefix}-postgres"]
  labels              = local.labels
  deletion_protection = var.deletion_protection
  boot_disk {
    initialize_params {
      image = "ubuntu-os-cloud/ubuntu-2404-lts-amd64"
      size  = 10
      type  = "pd-balanced"
    }
  }
  attached_disk {
    source      = google_compute_disk.data.id
    device_name = "pgdata"
  }
  network_interface {
    subnetwork = google_compute_subnetwork.main.id
    network_ip = "10.48.0.10"
  }
  service_account {
    email  = google_service_account.db.email
    scopes = ["cloud-platform"]
  }
  metadata = { enable-oslogin = "TRUE", block-project-ssh-keys = "TRUE" }
  metadata_startup_script = templatefile("${path.module}/db-startup.sh.tftpl", {
    project_id = var.project_id
    secret_id  = google_secret_manager_secret.secrets["db-password"].secret_id
    bucket     = google_storage_bucket.reports.name
  })
  shielded_instance_config { enable_secure_boot = true }
  depends_on = [google_compute_router_nat.main, google_secret_manager_secret_iam_member.db, google_storage_bucket_iam_member.backup]
}
resource "google_compute_firewall" "db" {
  name          = "${var.prefix}-postgres"
  network       = google_compute_network.main.id
  target_tags   = ["${var.prefix}-postgres"]
  source_ranges = ["10.48.0.0/24", "10.49.0.0/16"]
  allow {
    protocol = "tcp"
    ports    = ["5432"]
  }
}
resource "google_compute_firewall" "iap" {
  name          = "${var.prefix}-iap-ssh"
  network       = google_compute_network.main.id
  target_tags   = ["${var.prefix}-postgres"]
  source_ranges = ["35.235.240.0/20"]
  allow {
    protocol = "tcp"
    ports    = ["22"]
  }
}
resource "google_service_account" "reporter" {
  account_id = "${var.prefix}-reporter"
  depends_on = [google_project_service.apis]
}
resource "google_secret_manager_secret_iam_member" "reporter" {
  secret_id = google_secret_manager_secret.secrets["api-token"].id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.reporter.email}"
}
resource "google_storage_bucket_iam_member" "reporter" {
  bucket = google_storage_bucket.reports.name
  role   = "roles/storage.objectCreator"
  member = "serviceAccount:${google_service_account.reporter.email}"
}
resource "google_service_account" "scheduler" {
  account_id = "${var.prefix}-scheduler"
  depends_on = [google_project_service.apis]
}
resource "google_service_account" "build" {
  account_id = "${var.prefix}-build"
  depends_on = [google_project_service.apis]
}
resource "google_project_iam_member" "build" {
  for_each = toset(["roles/cloudbuild.builds.builder", "roles/logging.logWriter", "roles/artifactregistry.writer", "roles/storage.objectViewer"])
  project  = var.project_id
  role     = each.key
  member   = "serviceAccount:${google_service_account.build.email}"
}
output "config" {
  value = {
    project          = var.project_id, region = var.region, zone = var.zone, prefix = var.prefix
    cluster          = google_container_cluster.main.name, database_vm = google_compute_instance.db.name
    database_ip      = google_compute_instance.db.network_interface[0].network_ip
    bucket           = google_storage_bucket.reports.name
    image_repository = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.images.repository_id}"
    ip_name          = google_compute_global_address.api.name, ip = google_compute_global_address.api.address
    hostname         = "${replace(google_compute_global_address.api.address, ".", "-")}.sslip.io"
    reporter_sa      = google_service_account.reporter.email, scheduler_sa = google_service_account.scheduler.email
  }
}
