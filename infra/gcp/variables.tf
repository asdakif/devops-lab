variable "project_id" { type = string }
variable "region" { default = "us-central1" }
variable "zone" { default = "us-central1-a" }
variable "prefix" { default = "cmpe48a" }
variable "admin_cidr" {
  type        = string
  description = "Public IPv4 /32 of the operator, for GKE API access."
  validation {
    condition     = can(cidrhost(var.admin_cidr, 0)) && endswith(var.admin_cidr, "/32")
    error_message = "Use your current public IPv4 address with /32."
  }
}
variable "deletion_protection" {
  type    = bool
  default = true
}
locals {
  labels = { project = "cmpe48a", managed_by = "terraform" }
  services = toset([
    "compute.googleapis.com", "container.googleapis.com", "artifactregistry.googleapis.com",
    "secretmanager.googleapis.com", "storage.googleapis.com", "iam.googleapis.com",
    "cloudbuild.googleapis.com", "cloudfunctions.googleapis.com", "run.googleapis.com",
    "cloudscheduler.googleapis.com", "logging.googleapis.com", "monitoring.googleapis.com", "iap.googleapis.com"
  ])
}
