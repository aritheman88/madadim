#!/usr/bin/env bash
# Deploy (or update) the madadim.net/legislation chat backend: IAM role + Lambda (python3.13, zip) +
# Function URL. Shares with the /laws chat (pipelines/laws/chat/deploy.sh, which must have run once):
# its S3 bucket (this chat's database is the object legislation.sqlite), its DynamoDB usage table (keys
# "leg#...") and its API key (pipelines/laws/.env, Console workspace madadim-laws, $50/month).
# Idempotent: rerun after changing app.py or legtools.py.
#   bash chat/deploy.sh            code + config
#   bash chat/deploy.sh --db       also upload legislation.sqlite (build_db.py --upload does this weekly)
set -euo pipefail
cd "$(dirname "$0")/.."
REGION=eu-central-1
ACCT=$(aws sts get-caller-identity --query Account --output text)
FN=madadim-legislation-chat
ROLE=madadim-legislation-chat-role
TABLE=madadim-laws-chat-usage
BUCKET=madadim-laws-data-$ACCT-$REGION
KEYFILE=../laws/.env
export AWS_DEFAULT_REGION=$REGION
[ -f "$KEYFILE" ] || { echo "Missing pipelines/laws/.env with ANTHROPIC_API_KEY (the /laws chat's key)"; exit 1; }
aws s3api head-bucket --bucket "$BUCKET" || { echo "Bucket $BUCKET missing: run pipelines/laws/chat/deploy.sh first"; exit 1; }

if [ "${1:-}" = "--db" ]; then
  aws s3 cp legislation.sqlite "s3://$BUCKET/legislation.sqlite" --only-show-errors
  echo "uploaded legislation.sqlite"
fi

# --- IAM role: logs, read the db object, update the counters
if ! aws iam get-role --role-name $ROLE >/dev/null 2>&1; then
  aws iam create-role --role-name $ROLE --assume-role-policy-document \
    '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"lambda.amazonaws.com"},"Action":"sts:AssumeRole"}]}' >/dev/null
  aws iam attach-role-policy --role-name $ROLE --policy-arn arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole
  NEW_ROLE=1
fi
aws iam put-role-policy --role-name $ROLE --policy-name access --policy-document "{\"Version\":\"2012-10-17\",\"Statement\":[
  {\"Effect\":\"Allow\",\"Action\":\"s3:GetObject\",\"Resource\":\"arn:aws:s3:::$BUCKET/legislation.sqlite\"},
  {\"Effect\":\"Allow\",\"Action\":[\"dynamodb:UpdateItem\",\"dynamodb:GetItem\"],\"Resource\":\"arn:aws:dynamodb:$REGION:$ACCT:table/$TABLE\"}]}"
[ "${NEW_ROLE:-}" = 1 ] && sleep 12  # a new role takes a few seconds before Lambda can assume it

# --- package: app + tools + anthropic SDK built for Linux
rm -rf chat/build chat/build.zip && mkdir -p chat/build
python -m pip install -q anthropic --platform manylinux2014_x86_64 --python-version 3.13 \
  --only-binary=:all: --implementation cp --target chat/build
cp chat/app.py legtools.py chat/build/
(cd chat/build && python -c "import shutil; shutil.make_archive('../build', 'zip', '.')")

# --- environment (written to a temp file so the key is not on any command line)
ENVF=chat/.lambda_env.json
trap 'rm -f "$ENVF"' EXIT
python - "$ENVF" "$BUCKET" "$TABLE" "$KEYFILE" "$FN" <<'EOF'
import json, secrets, sys, subprocess
out, bucket, table, keyfile, fn = sys.argv[1:6]
key = next(l.split("=", 1)[1].strip().strip('"').strip("'") for l in open(keyfile, encoding="utf-8")
           if l.strip().startswith("ANTHROPIC_API_KEY="))
try:  # keep the IP salt and limits stable across deploys
    cur = json.loads(subprocess.run(["aws", "lambda", "get-function-configuration", "--function-name", fn,
        "--query", "Environment.Variables", "--output", "json"], capture_output=True, text=True, check=True).stdout or "{}") or {}
except Exception:
    cur = {}
env = {"ANTHROPIC_API_KEY": key, "DB_BUCKET": bucket, "DB_KEY": "legislation.sqlite", "USAGE_TABLE": table,
       "IP_SALT": cur.get("IP_SALT") or secrets.token_hex(16),
       "MAX_PER_IP": cur.get("MAX_PER_IP", "30"), "MAX_DAY_USD": cur.get("MAX_DAY_USD", "2")}
json.dump({"Variables": env}, open(out, "w"))
EOF

# --- function
if aws lambda get-function --function-name $FN >/dev/null 2>&1; then
  aws lambda update-function-code --function-name $FN --zip-file fileb://chat/build.zip >/dev/null
  aws lambda wait function-updated --function-name $FN
  aws lambda update-function-configuration --function-name $FN --environment "file://$ENVF" \
    --timeout 300 --memory-size 1024 >/dev/null
else
  aws lambda create-function --function-name $FN --runtime python3.13 --handler app.handler \
    --role "arn:aws:iam::$ACCT:role/$ROLE" --zip-file fileb://chat/build.zip --environment "file://$ENVF" \
    --timeout 300 --memory-size 1024 --architectures x86_64 >/dev/null
fi
aws lambda wait function-updated --function-name $FN
# at most 3 questions in flight at once: a hard ceiling on burst spend
aws lambda put-function-concurrency --function-name $FN --reserved-concurrent-executions 3 >/dev/null

# --- public Function URL, browser calls only from madadim.net (CORS)
CORS='AllowOrigins=https://madadim.net,http://127.0.0.1:8765,AllowMethods=POST,AllowHeaders=content-type,MaxAge=86400'
if ! aws lambda get-function-url-config --function-name $FN >/dev/null 2>&1; then
  aws lambda create-function-url-config --function-name $FN --auth-type NONE --cors "$CORS" >/dev/null
  aws lambda add-permission --function-name $FN --statement-id public-url --action lambda:InvokeFunctionUrl \
    --principal '*' --function-url-auth-type NONE >/dev/null
  # since 2025 a public URL also needs InvokeFunction, conditioned on the call coming via the URL;
  # aws-cli 2.27 lacks the flag, so boto3 (in the laws .venv) adds it
  ../laws/.venv/Scripts/python -c "import boto3; boto3.client('lambda', region_name='$REGION').add_permission(
    FunctionName='$FN', StatementId='public-invoke', Action='lambda:InvokeFunction', Principal='*',
    InvokedViaFunctionUrl=True)"
else
  aws lambda update-function-url-config --function-name $FN --cors "$CORS" >/dev/null
fi
echo "URL: $(aws lambda get-function-url-config --function-name $FN --query FunctionUrl --output text)"
