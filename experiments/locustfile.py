"""Bounded synthetic task workload. Never targets a host unless supplied explicitly."""
import os
import uuid
from locust import HttpUser, task, between

class TaskUser(HttpUser):
    wait_time = between(float(os.getenv('WAIT_MIN', '1')), float(os.getenv('WAIT_MAX', '2')))

    def on_start(self):
        token = os.environ.get('API_TOKEN')
        if not token:
            raise RuntimeError('API_TOKEN is required')
        self.client.max_redirects = 0
        self.client.headers.update({'Authorization': 'Bearer ' + token})
        self.task_id = None
        with self.client.post('/tasks', json={'title': 'load-' + uuid.uuid4().hex}, catch_response=True) as response:
            if response.status_code == 201:
                self.task_id = response.json()['id']
            else:
                response.failure('Task setup failed')

    @task(3)
    def browse(self):
        self.client.get('/tasks?limit=50&offset=0', name='/tasks')

    @task(1)
    def read(self):
        if self.task_id:
            self.client.get('/tasks/' + self.task_id, name='/tasks/:id')

    @task(1)
    def complete(self):
        if self.task_id:
            self.client.patch('/tasks/' + self.task_id, json={'completed': True}, name='/tasks/:id')

    def on_stop(self):
        if self.task_id:
            self.client.delete('/tasks/' + self.task_id, name='/tasks/:id')
