# Deploying to Google Cloud

Two Cloud Run services share one image: a public API and a private worker. Firestore holds the
runs, Cloud Tasks delivers the work, and Cloud Scheduler looks for lost runs every ten minutes.
Nothing runs while idle.

| | Public API | Worker |
| --- | --- | --- |
| Reachable from | The internet, with an access token | Cloud Tasks and Cloud Scheduler only |
| Can read the model key | No | Yes |
| Most copies at once | 1 | 4, one stage each |

## Cost

Light use should fit Google's [free allowances](https://docs.cloud.google.com/free/docs/free-cloud-features).
If someone kept every copy busy all month, Cloud Run could cost roughly $330, so set a **spend
cap**: Billing, Budgets & caps, Create new, Spend cap enforcement, then pick this project and
Cloud Run. A cap is not instant, and it does not cover the other services.

Google closes a free trial after 90 days or $300 and later deletes its resources. To keep the
deployment, upgrade to a paid account before then. The free allowances still apply.

## Steps

You need a project with billing, plus `gcloud`, `terraform` and Docker. Run these from the
repository's top folder.

1. Sign in, and allow Terraform to manage the project.

   ```
   gcloud auth login
   gcloud config set project PROJECT_ID
   gcloud auth application-default login
   gcloud services enable cloudresourcemanager.googleapis.com serviceusage.googleapis.com
   ```

2. Create `deploy/terraform.tfvars`. Git ignores it. `surefoot token NAME` prints a token to keep
   and the matching entry for `api_tokens`.

   ```
   project        = "PROJECT_ID"
   project_number = "NUMBER"
   api_tokens     = "NAME:HASH"
   ```

   `gcloud projects describe PROJECT_ID --format="value(projectNumber)"` prints the number.

3. Create everything except the services, which need an image and a key first.

   ```
   terraform -chdir=deploy init
   terraform -chdir=deploy apply
   ```

4. Add the Gemini key in the console: Secret Manager, `gemini-api-key`, New version. Terraform never
   sees it.

5. Build and push the image. `terraform -chdir=deploy output -raw registry` prints `REGISTRY`.

   ```
   gcloud auth configure-docker us-central1-docker.pkg.dev
   docker build -t REGISTRY:COMMIT .
   docker push REGISTRY:COMMIT
   ```

6. Add `image = "REGISTRY:COMMIT"` to `terraform.tfvars` and apply again. It prints both addresses.

7. Check it from the outside. This tries to get in without a token, sends a duplicate request and does one real run.
   It reads your token from `SUREFOOT_TOKEN` in `.env`.

   ```
   python deploy/check.py API_URL WORKER_URL
   ```

   Right after the first deployment, the run can take a minute while Google rolls out permissions.

To release a new version, repeat steps 5 and 6. To remove everything, including stored runs, run
`terraform -chdir=deploy destroy`. Google blocks a deleted queue's name for several days, so
deploying again soon after needs a different queue name.

The public demo's daily limits are the `demo` variable in `variables.tf`. The main README shows how
to switch live runs off at once. `python deploy/record.py API_URL` replaces the page's recorded run.

Terraform's state stays on your machine and is not in Git. Keep it: without it, Terraform no longer
knows what it created.
