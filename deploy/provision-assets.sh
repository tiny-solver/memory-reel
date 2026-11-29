#!/usr/bin/env bash
# Run on linux-1. Only the generated public demo files belong in this bucket.
set -euo pipefail
export PATH="$HOME/.local/bin:/usr/local/bin:$PATH"
endpoint=http://192.168.0.14:9000
bucket=memory-reel-assets
credential_path=secret/tinysolver/memory-reel/assets
client=quay.io/minio/mc:RELEASE.2022-12-24T15-21-38Z

if ! vault kv get "$credential_path" >/dev/null 2>&1; then
  studio_secret="$(openssl rand -hex 24)"
  printf '%s' "$studio_secret" | vault kv put "$credential_path" ACCESS_KEY="$bucket" SECRET_KEY=- >/dev/null
  unset studio_secret
fi
admin_key="$(vault kv get -field=MINIO_ACCESS_KEY secret/services/webtoon-maker)"
admin_secret="$(vault kv get -field=MINIO_SECRET_KEY secret/services/webtoon-maker)"
export MC_HOST_nas="http://$admin_key:$admin_secret@${endpoint#http://}"
export STUDIO_BUCKET="$bucket"
STUDIO_SECRET="$(vault kv get -field=SECRET_KEY "$credential_path")"
export STUDIO_SECRET
unset admin_key admin_secret

docker run --rm -i --network host -e MC_HOST_nas -e STUDIO_BUCKET -e STUDIO_SECRET --entrypoint sh "$client" -s <<'MC'
set -eu
mc mb --ignore-existing "nas/$STUDIO_BUCKET" >/dev/null
cat > /tmp/memory-reel-policy.json <<JSON
{"Version":"2012-10-17","Statement":[
 {"Effect":"Allow","Action":["s3:GetObject","s3:PutObject","s3:DeleteObject"],"Resource":["arn:aws:s3:::$STUDIO_BUCKET/*"]},
 {"Effect":"Allow","Action":["s3:ListBucket","s3:GetBucketLocation"],"Resource":["arn:aws:s3:::$STUDIO_BUCKET"]}
]}
JSON
mc admin policy add nas "$STUDIO_BUCKET-rw" /tmp/memory-reel-policy.json >/dev/null
mc admin user add nas "$STUDIO_BUCKET" "$STUDIO_SECRET" >/dev/null
mc admin policy set nas "$STUDIO_BUCKET-rw" "user=$STUDIO_BUCKET" >/dev/null
mc anonymous set download "nas/$STUDIO_BUCKET" >/dev/null
MC
unset MC_HOST_nas STUDIO_SECRET
printf '%s\n' "Public demo assets bucket ready: $bucket"
