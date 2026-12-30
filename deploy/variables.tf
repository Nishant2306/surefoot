variable "project" {
  description = "Google Cloud project ID."
  type        = string
}

variable "project_number" {
  description = "Google Cloud project number, which is part of every Cloud Run URL."
  type        = string
  validation {
    condition     = can(regex("^[0-9]+$", var.project_number))
    error_message = "Use the project number (digits only), not the project ID."
  }
}

variable "region" {
  description = "Where everything runs."
  type        = string
  default     = "us-central1"
}

variable "image" {
  description = "Container image to run. Leave empty the first time, to create the registry and the secret before anything needs them."
  type        = string
  default     = ""
}

variable "api_tokens" {
  description = "Who may call the API, as owner:sha256,owner:sha256. Make an entry with `surefoot token NAME`. These are hashes, not tokens."
  type        = string
  default     = ""
  validation {
    condition     = var.api_tokens == "" || can(regex("^[^:,]+:[0-9a-f]{64}(,[^:,]+:[0-9a-f]{64})*$", var.api_tokens))
    error_message = "Must look like owner:sha256,owner:sha256."
  }
}

variable "model" {
  description = "The model that workers call."
  type        = string
  default     = "gemini"
}

variable "demo" {
  description = "How many runs the public demo allows. Set runs_per_day to 0 to close it."
  type = object({
    runs_per_day     = number
    runs_per_visitor = number
    runs_per_minute  = number
  })
  default = { runs_per_day = 40, runs_per_visitor = 5, runs_per_minute = 2 }
}
