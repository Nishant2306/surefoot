locals {
  services = [
    "artifactregistry", "cloudscheduler", "cloudtasks", "firestore", "iam", "run", "secretmanager",
  ]
  deployed = var.image != ""

  # Known before the worker exists, so the worker can be told its own address.
  worker_name = "surefoot-worker"
  worker_url  = "https://${local.worker_name}-${var.project_number}.${var.region}.run.app"

  runtimes = { api = google_service_account.api, worker = google_service_account.worker }

  settings = {
    GOOGLE_CLOUD_PROJECT  = var.project
    SUREFOOT_MODEL        = var.model
    SUREFOOT_QUEUE        = google_cloud_tasks_queue.stages.id
    SUREFOOT_WORKER_URL   = local.worker_url
    SUREFOOT_TASK_ACCOUNT = google_service_account.tasks.email
  }
}

resource "google_project_service" "enabled" {
  for_each           = toset(local.services)
  service            = "${each.key}.googleapis.com"
  disable_on_destroy = false
}

# --- Storage -----------------------------------------------------------------------------

resource "google_firestore_database" "runs" {
  name            = "(default)" # The free allowance covers one database per project.
  location_id     = var.region
  type            = "FIRESTORE_NATIVE"
  deletion_policy = "DELETE"
  depends_on      = [google_project_service.enabled]
}

# Runs and briefs are stored as one large value that is never searched, so do not index them.
resource "google_firestore_field" "unsearched" {
  for_each   = { runs = "document", artifacts = "data" }
  database   = google_firestore_database.runs.name
  collection = each.key
  field      = each.value
  index_config {}
}

# Counters of demo use hold hashed visitor addresses. Firestore deletes them after two days.
resource "google_firestore_field" "demo_days_expire" {
  database   = google_firestore_database.runs.name
  collection = "demo_days"
  field      = "expires_at"
  ttl_config {}
}

resource "google_artifact_registry_repository" "images" {
  repository_id = "surefoot"
  location      = var.region
  format        = "DOCKER"
  depends_on    = [google_project_service.enabled]

  # Old images are the one thing here that would quietly grow past the free allowance.
  cleanup_policies {
    id     = "keep-recent"
    action = "KEEP"
    most_recent_versions {
      keep_count = 3
    }
  }
  cleanup_policies {
    id     = "delete-older"
    action = "DELETE"
    condition {
      older_than = "86400s"
    }
  }
}

# Terraform creates the empty secret. The key is added by hand, so it never enters the state.
resource "google_secret_manager_secret" "gemini_key" {
  secret_id = "gemini-api-key"
  replication {
    auto {}
  }
  depends_on = [google_project_service.enabled]
}

# --- Who may do what ---------------------------------------------------------------------

resource "google_service_account" "api" {
  account_id = "surefoot-api"
  depends_on = [google_project_service.enabled]
}

resource "google_service_account" "worker" {
  account_id = "surefoot-worker"
  depends_on = [google_project_service.enabled]
}

# Cloud Tasks and Cloud Scheduler call the worker as this account. It can do nothing else.
resource "google_service_account" "tasks" {
  account_id = "surefoot-tasks"
  depends_on = [google_project_service.enabled]
}

resource "google_project_iam_member" "database" {
  for_each = local.runtimes
  project  = var.project
  role     = "roles/datastore.user"
  member   = each.value.member
}

resource "google_cloud_tasks_queue_iam_member" "enqueue" {
  for_each = local.runtimes
  name     = google_cloud_tasks_queue.stages.name
  location = var.region
  role     = "roles/cloudtasks.enqueuer"
  member   = each.value.member
}

# Needed to create a task that carries the tasks account's identity.
resource "google_service_account_iam_member" "act_as_tasks" {
  for_each           = local.runtimes
  service_account_id = google_service_account.tasks.name
  role               = "roles/iam.serviceAccountUser"
  member             = each.value.member
}

# Google's own Cloud Tasks service signs that identity.
resource "google_service_account_iam_member" "cloud_tasks_signs" {
  service_account_id = google_service_account.tasks.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:service-${var.project_number}@gcp-sa-cloudtasks.iam.gserviceaccount.com"
  depends_on         = [google_cloud_tasks_queue.stages] # Exists once Cloud Tasks is in use.
}

# Only the worker calls the model, so only the worker can read the key.
resource "google_secret_manager_secret_iam_member" "worker_reads_key" {
  secret_id = google_secret_manager_secret.gemini_key.id
  role      = "roles/secretmanager.secretAccessor"
  member    = google_service_account.worker.member
}

resource "google_cloud_run_v2_service_iam_member" "tasks_call_worker" {
  count    = local.deployed ? 1 : 0
  name     = google_cloud_run_v2_service.worker[0].name
  location = var.region
  role     = "roles/run.invoker"
  member   = google_service_account.tasks.member
}

# --- Work --------------------------------------------------------------------------------

# Google blocks reuse of a deleted queue's name for several days.
resource "google_cloud_tasks_queue" "stages" {
  name       = "surefoot-stages"
  location   = var.region
  depends_on = [google_project_service.enabled]

  rate_limits {
    max_concurrent_dispatches = 4
    max_dispatches_per_second = 5
  }

  # The engine decides when to retry a stage. This only covers a worker that did not answer.
  retry_config {
    max_attempts = 20
    min_backoff  = "1s"
    max_backoff  = "30s"
  }
}

# The backstop: finds runs whose tasks were lost.
resource "google_cloud_scheduler_job" "sweep" {
  count            = local.deployed ? 1 : 0
  name             = "surefoot-sweep"
  region           = var.region
  schedule         = "*/10 * * * *"
  attempt_deadline = "60s"

  http_target {
    http_method = "POST"
    uri         = "${local.worker_url}/sweep"
    oidc_token {
      service_account_email = google_service_account.tasks.email
      audience              = local.worker_url
    }
  }
}

# An idle copy is kept for up to 15 minutes. Asking for the page more often than that usually
# keeps one ready, so visitors do not wait for it to start.
resource "google_cloud_scheduler_job" "keep_ready" {
  count            = local.deployed ? 1 : 0
  name             = "surefoot-keep-ready"
  region           = var.region
  schedule         = "*/10 * * * *"
  attempt_deadline = "30s"
  http_target {
    http_method = "GET"
    uri         = "${google_cloud_run_v2_service.api[0].uri}/health"
  }
}

resource "google_cloud_run_v2_service" "worker" {
  count               = local.deployed ? 1 : 0
  name                = local.worker_name
  location            = var.region
  deletion_protection = false
  ingress             = "INGRESS_TRAFFIC_INTERNAL_ONLY" # Cloud Tasks and Scheduler count.

  template {
    service_account                  = google_service_account.worker.email
    timeout                          = "600s" # As long as Cloud Tasks waits for an answer.
    max_instance_request_concurrency = 1      # So a killed worker loses only its own stage.
    scaling {
      min_instance_count = 0
      max_instance_count = 4 # Two runs at once, each with two specialists.
    }
    containers {
      image = var.image
      args  = ["surefoot.web:worker"]
      resources {
        limits            = { cpu = "1", memory = "512Mi" }
        cpu_idle          = true
        startup_cpu_boost = true
      }
      dynamic "env" {
        for_each = local.settings
        content {
          name  = env.key
          value = env.value
        }
      }
      env {
        name = "GEMINI_API_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.gemini_key.secret_id
            version = "latest"
          }
        }
      }
    }
  }

  depends_on = [
    google_firestore_database.runs,
    google_project_iam_member.database,
    google_secret_manager_secret_iam_member.worker_reads_key,
  ]
}

resource "google_cloud_run_v2_service" "api" {
  count                = local.deployed ? 1 : 0
  name                 = "surefoot-api"
  location             = var.region
  deletion_protection  = false
  ingress              = "INGRESS_TRAFFIC_ALL"
  invoker_iam_disabled = true # Public. The app checks its own access tokens.

  template {
    service_account                  = google_service_account.api.email
    timeout                          = "30s"
    max_instance_request_concurrency = 40
    scaling {
      min_instance_count = 0
      max_instance_count = 1
    }
    containers {
      image = var.image
      args  = ["surefoot.web:api"]
      resources {
        limits            = { cpu = "1", memory = "512Mi" }
        cpu_idle          = true
        startup_cpu_boost = true
      }
      dynamic "env" {
        for_each = merge(local.settings, {
          SUREFOOT_API_TOKENS = var.api_tokens
          SUREFOOT_DEMO       = jsonencode(var.demo)
        })
        content {
          name  = env.key
          value = env.value
        }
      }
    }
  }

  lifecycle {
    precondition {
      condition     = var.api_tokens != ""
      error_message = "Set api_tokens, or nobody could use the API."
    }
  }

  depends_on = [google_firestore_database.runs, google_project_iam_member.database]
}
