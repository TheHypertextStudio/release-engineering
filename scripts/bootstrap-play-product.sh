#!/usr/bin/env bash
# Idempotent turnkey bootstrap for Hypertext Studio Play products using
# TheHypertextStudio/release-engineering/infra/modules/product.
set -euo pipefail

REPO=""
PRODUCT=""
PACKAGE_ID=""
GCP_PROJECT="hypertext-studio-releases"
REGION="us-central1"
DISTRIBUTION_BUCKET=""
PRODUCT_DIR=""
GENERATE_KEYSTORE=false
FORCE_ROTATE_KEYSTORE=false

usage() {
  cat <<'EOF'
Usage: bootstrap-play-product.sh [options]

Options:
  --product-dir <path>          Local checkout with studio.yaml (populates --repo, --product, --package-id)
  --repo <owner/repo>           GitHub repository (overrides studio.yaml)
  --product <name>              Studio product id (overrides studio.yaml)
  --package-id <id>             Android applicationId (overrides studio.yaml)
  --gcp-project <id>            GCP project id for WIF/service accounts (default: hypertext-studio-releases)
  --region <region>             GCP region (default: us-central1)
  --distribution-bucket <name>  Optional GCS distribution bucket (disabled when empty)
  --generate-keystore           Generate a PKCS12 upload keystore locally and save all 4 GitHub secrets
  --force-rotate-keystore       Replace any existing local keystore and overwrite staging secrets
  -h, --help                    Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo) REPO="${2:?Missing value for --repo}"; shift 2 ;;
    --product) PRODUCT="${2:?Missing value for --product}"; shift 2 ;;
    --package-id) PACKAGE_ID="${2:?Missing value for --package-id}"; shift 2 ;;
    --gcp-project) GCP_PROJECT="${2:?Missing value for --gcp-project}"; shift 2 ;;
    --region) REGION="${2:?Missing value for --region}"; shift 2 ;;
    --distribution-bucket) DISTRIBUTION_BUCKET="${2:?Missing value for --distribution-bucket}"; shift 2 ;;
    --product-dir) PRODUCT_DIR="${2:?Missing value for --product-dir}"; shift 2 ;;
    --generate-keystore) GENERATE_KEYSTORE=true; shift ;;
    --force-rotate-keystore) GENERATE_KEYSTORE=true; FORCE_ROTATE_KEYSTORE=true; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

SCRIPT_DIR="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ENGINE_ROOT="$(CDPATH='' cd -- "$SCRIPT_DIR/.." && pwd)"
MODULE_DIR="$ENGINE_ROOT/infra/modules/product"

for cmd in gcloud gh terraform jq python3; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "Missing required command: $cmd" >&2
    exit 1
  fi
done

if [[ -n "$PRODUCT_DIR" ]]; then
  MANIFEST_PATH="$PRODUCT_DIR/studio.yaml"
  if [[ ! -f "$MANIFEST_PATH" ]]; then
    echo "Expected studio.yaml in --product-dir: $MANIFEST_PATH" >&2
    exit 1
  fi
  RESOLVED_FIELDS="$(
    PYTHONPATH="$ENGINE_ROOT" python3 - "$MANIFEST_PATH" <<'PY'
import sys
from studio.config import load_config

data = load_config(sys.argv[1]).data
play = next(
    (
        component
        for component in data.get("components", [])
        if component.get("distribution") == "play"
    ),
    {},
)
print(f"{data.get('product', '')}\t{data.get('repository', '')}\t{play.get('application_id', '')}")
PY
  )"
  IFS=$'\t' read -r MANIFEST_PRODUCT MANIFEST_REPO MANIFEST_PACKAGE_ID <<<"$RESOLVED_FIELDS"
  PRODUCT="${PRODUCT:-${MANIFEST_PRODUCT:-}}"
  REPO="${REPO:-${MANIFEST_REPO:-}}"
  PACKAGE_ID="${PACKAGE_ID:-${MANIFEST_PACKAGE_ID:-}}"
fi

if [[ -z "$REPO" || -z "$PRODUCT" || -z "$PACKAGE_ID" || -z "$GCP_PROJECT" ]]; then
  echo "Missing required options. Pass --product-dir or --repo/--product/--package-id (plus non-empty --gcp-project)." >&2
  usage >&2
  exit 2
fi

echo "Step 1/7: Checking Google Cloud authentication..."
if ! gcloud auth print-access-token >/dev/null 2>&1; then
  echo "  -> Launching gcloud auth login..."
  gcloud auth login
fi
if ! gcloud auth application-default print-access-token >/dev/null 2>&1; then
  echo "  -> Launching gcloud auth application-default login..."
  gcloud auth application-default login
fi

echo "Step 2/7: Verifying GitHub CLI and repository metadata for $REPO..."
if ! gh auth status >/dev/null 2>&1; then
  echo "GitHub CLI is not authenticated. Run 'gh auth refresh -h github.com -s repo,workflow' and retry." >&2
  exit 1
fi
REPO_JSON="$(gh api "repos/$REPO")"
REPOSITORY_ID="$(printf '%s' "$REPO_JSON" | jq -r '.id')"
OWNER_ID="$(printf '%s' "$REPO_JSON" | jq -r '.owner.id')"
DEFAULT_BRANCH="$(printf '%s' "$REPO_JSON" | jq -r '.default_branch')"
echo "  -> repository_id=$REPOSITORY_ID owner_id=$OWNER_ID default_branch=$DEFAULT_BRANCH"

echo "Step 3/7: Ensuring GCP project $GCP_PROJECT and required APIs..."
if ! gcloud projects describe "$GCP_PROJECT" >/dev/null 2>&1; then
  echo "  -> Creating GCP project $GCP_PROJECT..."
  gcloud projects create "$GCP_PROJECT" --name="$PRODUCT Release"
fi
gcloud config set project "$GCP_PROJECT" >/dev/null
gcloud auth application-default set-quota-project "$GCP_PROJECT" >/dev/null 2>&1 || true
gcloud services enable \
  iam.googleapis.com \
  iamcredentials.googleapis.com \
  androidpublisher.googleapis.com \
  playdeveloperreporting.googleapis.com \
  --project="$GCP_PROJECT"

if [[ -n "$DISTRIBUTION_BUCKET" ]]; then
  gcloud services enable storage.googleapis.com --project="$GCP_PROJECT"
  if ! gcloud storage buckets describe "gs://$DISTRIBUTION_BUCKET" >/dev/null 2>&1; then
    echo "  -> Creating distribution bucket gs://$DISTRIBUTION_BUCKET..."
    gcloud storage buckets create "gs://$DISTRIBUTION_BUCKET" --project="$GCP_PROJECT" --location="$REGION" --uniform-bucket-level-access
  fi
fi

echo "Step 4/7: Provisioning Workload Identity Federation and service accounts via Terraform..."
TF_DIR="${XDG_STATE_HOME:-${HOME:?HOME is required}/.local/state}/hypertext-studio/bootstrap/$PRODUCT"
mkdir -p "$TF_DIR"
cat > "$TF_DIR/main.tf" <<EOF
module "product" {
  source              = "$MODULE_DIR"
  project_id          = "$GCP_PROJECT"
  product             = "$PRODUCT"
  region              = "$REGION"
  distribution_bucket = "$DISTRIBUTION_BUCKET"
  repository_id       = "$REPOSITORY_ID"
  owner_id            = "$OWNER_ID"
  default_branch      = "$DEFAULT_BRANCH"
}

output "workload_identity_providers" {
  value = module.product.workload_identity_providers
}

output "service_accounts" {
  value = module.product.service_accounts
}
EOF
terraform -chdir="$TF_DIR" init -upgrade=false >/dev/null
terraform -chdir="$TF_DIR" apply -auto-approve

TF_OUT="$(terraform -chdir="$TF_DIR" output -json)"
STAGING_WIF="$(printf '%s' "$TF_OUT" | jq -r '.workload_identity_providers.value.candidate')"
STAGING_SA="$(printf '%s' "$TF_OUT" | jq -r '.service_accounts.value.candidate')"
PROD_WIF="$(printf '%s' "$TF_OUT" | jq -r '.workload_identity_providers.value.promote')"
PROD_SA="$(printf '%s' "$TF_OUT" | jq -r '.service_accounts.value.promote')"

echo "Step 5/7: Binding GitHub environments (staging, production) and Play upload secrets on $REPO..."
gh api --method PUT "repos/$REPO/environments/staging" >/dev/null
gh api --method PUT "repos/$REPO/environments/production" >/dev/null

gh variable set STUDIO_STAGING_WIF_PROVIDER --repo "$REPO" --env staging --body "$STAGING_WIF"
gh variable set STUDIO_STAGING_SERVICE_ACCOUNT --repo "$REPO" --env staging --body "$STAGING_SA"
# Health jobs may run in production when health_access is enabled, so mirror staging variables at repo scope too.
gh variable set STUDIO_STAGING_WIF_PROVIDER --repo "$REPO" --body "$STAGING_WIF"
gh variable set STUDIO_STAGING_SERVICE_ACCOUNT --repo "$REPO" --body "$STAGING_SA"

gh variable set STUDIO_PRODUCTION_WIF_PROVIDER --repo "$REPO" --env production --body "$PROD_WIF"
gh variable set STUDIO_PRODUCTION_SERVICE_ACCOUNT --repo "$REPO" --env production --body "$PROD_SA"

EXISTING_STAGING_SECRETS="$(gh secret list --repo "$REPO" --env staging --json name --jq '.[].name' || true)"
EXISTING_REPO_SECRETS="$(gh secret list --repo "$REPO" --json name --jq '.[].name' || true)"
has_secret() {
  local name="$1"
  grep -qx "$name" <<<"$EXISTING_STAGING_SECRETS" || grep -qx "$name" <<<"$EXISTING_REPO_SECRETS"
}

generate_upload_keystore() {
  if ! command -v keytool >/dev/null 2>&1; then
    echo "Missing required command to generate an upload keystore: keytool" >&2
    exit 1
  fi
  if [[ "$FORCE_ROTATE_KEYSTORE" != "true" ]]; then
    local legacy_keystore_secret=""
    legacy_keystore_secret="$(printf '%s\n%s\n' "$EXISTING_STAGING_SECRETS" "$EXISTING_REPO_SECRETS" | grep -E 'KEYSTORE|STORE_BASE64' | head -n 1 || true)"
    if [[ -n "$legacy_keystore_secret" ]]; then
      echo "Existing keystore secret '$legacy_keystore_secret' found in $REPO; migrate or delete legacy secrets first, or pass --force-rotate-keystore to avoid duplicating keystores." >&2
      exit 1
    fi
  fi
  local signing_dir keystore_path password_path cert_path keystore_alias keystore_pass keystore_b64 cert_hashes sha256_hex webauthn_origin
  signing_dir="${XDG_STATE_HOME:-${HOME:?HOME is required}/.local/state}/hypertext-studio/signing/$PRODUCT"
  mkdir -p "$signing_dir"
  chmod 700 "$signing_dir"
  keystore_path="$signing_dir/upload.jks"
  password_path="$signing_dir/upload-keystore.password"
  cert_path="$signing_dir/upload-certificate.pem"
  keystore_alias="upload"
  if [[ -e "$keystore_path" || -e "$password_path" || -e "$cert_path" ]]; then
    if [[ "$FORCE_ROTATE_KEYSTORE" == "true" ]]; then
      rm -f "$keystore_path" "$password_path" "$cert_path"
    else
      echo "Keystore already exists at $keystore_path; pass --force-rotate-keystore to replace it or supply its path explicitly." >&2
      exit 1
    fi
  fi
  keystore_pass="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
  (
    umask 077
    printf '%s\n' "$keystore_pass" > "$password_path"
    chmod 600 "$password_path"
  )
  STUDIO_KS_PASS="$keystore_pass" keytool -genkeypair \
    -noprompt \
    -keystore "$keystore_path" \
    -storetype PKCS12 \
    -alias "$keystore_alias" \
    -keyalg RSA \
    -keysize 2048 \
    -validity 10000 \
    -dname "CN=$PRODUCT, O=Hypertext Studio" \
    -storepass:env STUDIO_KS_PASS \
    -keypass:env STUDIO_KS_PASS >/dev/null
  chmod 600 "$keystore_path"
  STUDIO_KS_PASS="$keystore_pass" keytool -exportcert \
    -rfc \
    -keystore "$keystore_path" \
    -alias "$keystore_alias" \
    -storepass:env STUDIO_KS_PASS > "$cert_path"
  chmod 644 "$cert_path"
  keystore_b64="$(base64 < "$keystore_path" | tr -d '\n')"
  printf '%s' "$keystore_b64" | gh secret set ANDROID_UPLOAD_KEYSTORE_BASE64 --repo "$REPO" --env staging
  printf '%s' "$keystore_pass" | gh secret set ANDROID_UPLOAD_KEYSTORE_PASSWORD --repo "$REPO" --env staging
  printf '%s' "$keystore_alias" | gh secret set ANDROID_UPLOAD_KEY_ALIAS --repo "$REPO" --env staging
  printf '%s' "$keystore_pass" | gh secret set ANDROID_UPLOAD_KEY_PASSWORD --repo "$REPO" --env staging
  cert_hashes="$(
    STUDIO_KS_PASS="$keystore_pass" keytool -exportcert \
      -keystore "$keystore_path" \
      -alias "$keystore_alias" \
      -storepass:env STUDIO_KS_PASS | python3 -c '
import base64, hashlib, sys
digest = hashlib.sha256(sys.stdin.buffer.read()).digest()
print(":".join(f"{b:02X}" for b in digest) + "\tandroid:apk-key-hash:" + base64.urlsafe_b64encode(digest).decode().rstrip("="))
'
  )"
  unset STUDIO_KS_PASS keystore_pass keystore_b64
  IFS=$'\t' read -r sha256_hex webauthn_origin <<<"$cert_hashes"
  echo "  -> Generated upload keystore: $keystore_path (alias: $keystore_alias, mode: 0600)"
  echo "     Saved upload keystore password: $password_path (mode: 0600)"
  echo "     Saved public upload certificate PEM: $cert_path (mode: 0644)"
  echo "     Saved all 4 ANDROID_UPLOAD_* secrets to staging environment."
  echo "     Public certificate SHA-256: $sha256_hex"
  echo "     WebAuthn origin: $webauthn_origin"
}

MISSING_KEYSTORE_SECRETS=false
for secret_name in \
  ANDROID_UPLOAD_KEYSTORE_BASE64 \
  ANDROID_UPLOAD_KEYSTORE_PASSWORD \
  ANDROID_UPLOAD_KEY_ALIAS \
  ANDROID_UPLOAD_KEY_PASSWORD; do
  if ! has_secret "$secret_name"; then
    MISSING_KEYSTORE_SECRETS=true
    break
  fi
done

if [[ "$FORCE_ROTATE_KEYSTORE" == "true" ]]; then
  generate_upload_keystore
elif [[ "$MISSING_KEYSTORE_SECRETS" == "false" ]]; then
  echo "  -> Found all 4 existing Android upload signing secrets."
elif [[ "$GENERATE_KEYSTORE" == "true" ]]; then
  generate_upload_keystore
else
  for secret_name in \
    ANDROID_UPLOAD_KEYSTORE_BASE64 \
    ANDROID_UPLOAD_KEYSTORE_PASSWORD \
    ANDROID_UPLOAD_KEY_ALIAS \
    ANDROID_UPLOAD_KEY_PASSWORD; do
    if ! has_secret "$secret_name"; then
      echo "  -> Secret $secret_name is missing in $REPO (staging/repo)."
      if [[ "$secret_name" == "ANDROID_UPLOAD_KEYSTORE_BASE64" ]]; then
        INPUT_VAL=""
        read -r -p "     Path to existing upload .jks (paste base64, or press Enter/'G' to generate one automatically): " INPUT_VAL || INPUT_VAL=""
        if [[ -z "$INPUT_VAL" || "$INPUT_VAL" == "g" || "$INPUT_VAL" == "G" ]]; then
          generate_upload_keystore
          break
        elif [[ -f "$INPUT_VAL" ]]; then
          SECRET_VAL="$(base64 < "$INPUT_VAL" | tr -d '\n')"
        else
          SECRET_VAL="$INPUT_VAL"
        fi
      else
        SECRET_VAL=""
        read -r -s -p "     Enter value for $secret_name: " SECRET_VAL || SECRET_VAL=""
        echo ""
      fi
      if [[ -n "${SECRET_VAL:-}" ]]; then
        printf '%s' "$SECRET_VAL" | gh secret set "$secret_name" --repo "$REPO" --env staging
        echo "     Saved $secret_name to staging environment."
      else
        echo "     Skipped empty $secret_name; Play candidate upload will fail until set." >&2
      fi
    else
      echo "  -> Found existing secret $secret_name."
    fi
  done
fi

echo "Step 6/7: One-time Google Play Console actions required..."
cat <<EOF

  Open Google Play Console (https://play.google.com/console):
    1) Users and permissions -> Invite new users:
       - $STAGING_SA
         Permissions on $PACKAGE_ID:
           * View app information and download bulk reports
           * Release apps to testing tracks
       - $PROD_SA
         Permissions on $PACKAGE_ID:
           * View app information and download bulk reports
           * Release to production, exclude devices, and use Play App Signing
           * Release apps to testing tracks
    2) On $PACKAGE_ID -> Testing -> Open testing (beta):
       - Ensure Open testing is enabled and Data Safety / Content Rating / Privacy Policy
         forms are submitted so https://play.google.com/apps/testing/$PACKAGE_ID activates.
    3) Optional: Play Console -> Testing -> Internal testing -> Testers:
       - Copy the internal testing opt-in URL and set internal_testing_url in studio.yaml
         if you want track opt-in alongside the autopopulated Internal App Sharing link.

EOF
if [[ -t 0 ]]; then
  read -r -p "Press Enter once Play Console permissions are granted to continue..." _
fi

echo "Step 7/7: Verifying Cloudflare authentication and Play track access..."
if command -v wrangler >/dev/null 2>&1; then
  if ! wrangler whoami >/dev/null 2>&1; then
    echo "  -> Cloudflare Wrangler is not authenticated; run: wrangler login"
  else
    echo "  -> Cloudflare Wrangler authenticated."
  fi
fi

if [[ -n "$PRODUCT_DIR" && -f "$PRODUCT_DIR/studio.yaml" && -x "$PRODUCT_DIR/run" ]]; then
  echo "  -> Running ./run conform and checking Play tracks in $PRODUCT_DIR..."
  (cd "$PRODUCT_DIR" && ./run conform)
  if command -v gcloud >/dev/null 2>&1; then
    (cd "$PRODUCT_DIR" && ./run release tracks) || echo "  -> Note: Play track check requires active Play Console permissions for your account or CI dispatch: gh workflow run studio.yml -R $REPO -f action=tracks"
  fi
else
  echo "  -> Bootstrap complete. Trigger track inspection via: gh workflow run studio.yml -R $REPO -f action=tracks"
fi
