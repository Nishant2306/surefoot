# Checks the promises this deployment makes. Runs without a cloud account.
mock_provider "google" {
  mock_resource "google_service_account" {
    defaults = {
      name   = "projects/p/serviceAccounts/x@p.iam.gserviceaccount.com"
      member = "serviceAccount:x@p.iam.gserviceaccount.com"
    }
  }
}

variables {
  project        = "p"
  project_number = "123"
  # Set here because `terraform test` also reads your own terraform.tfvars.
  image      = ""
  api_tokens = ""
}

run "first_apply_starts_no_services" {
  command = plan
  assert {
    condition = (length(google_cloud_run_v2_service.api) + length(google_cloud_run_v2_service.worker)
    + length(google_cloud_scheduler_job.sweep)) == 0
    error_message = "Nothing can run before there is an image and a key."
  }
}

run "refuses_an_api_nobody_can_use" {
  command = plan
  variables {
    image = "example/surefoot:1"
  }
  expect_failures = [google_cloud_run_v2_service.api]
}

run "deployed" {
  variables {
    image      = "example/surefoot:1"
    api_tokens = "alice:0000000000000000000000000000000000000000000000000000000000000000"
  }

  assert {
    condition = (google_cloud_run_v2_service.worker[0].ingress == "INGRESS_TRAFFIC_INTERNAL_ONLY"
    && google_cloud_run_v2_service.worker[0].invoker_iam_disabled != true)
    error_message = "The worker must be private."
  }
  assert {
    condition = !contains(
    google_cloud_run_v2_service.api[0].template[0].containers[0].env[*].name, "GEMINI_API_KEY")
    error_message = "The public API must not get the model key."
  }
  assert {
    condition = alltrue([
      for s in [google_cloud_run_v2_service.api[0], google_cloud_run_v2_service.worker[0]] :
      s.template[0].scaling[0].min_instance_count == 0
      && s.template[0].scaling[0].max_instance_count <= 4
      && s.template[0].containers[0].resources[0].cpu_idle
    ])
    error_message = "Services must cost nothing when idle and have a ceiling when busy."
  }
  assert {
    condition     = google_cloud_run_v2_service.worker[0].template[0].max_instance_request_concurrency == 1
    error_message = "A killed worker must not take another stage with it."
  }
  assert {
    condition     = output.worker_url == "https://surefoot-worker-123.us-central1.run.app"
    error_message = "The worker address must follow Cloud Run's documented format."
  }
  assert {
    condition = (google_cloud_scheduler_job.sweep[0].http_target[0].oidc_token[0].audience
    == output.worker_url)
    error_message = "The sweep's identity must be meant for the worker."
  }
}
