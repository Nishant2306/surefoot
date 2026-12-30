output "registry" {
  description = "Push images here."
  value       = "${var.region}-docker.pkg.dev/${var.project}/${google_artifact_registry_repository.images.repository_id}/surefoot"
}

output "api_url" {
  description = "The public address, once an image is deployed."
  value       = one(google_cloud_run_v2_service.api[*].uri)
}

output "worker_url" {
  description = "The address given to Cloud Tasks. It must equal what Cloud Run reports."
  value       = local.worker_url
}
