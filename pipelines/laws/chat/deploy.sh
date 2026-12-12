#!/usr/bin/env bash
# Deploy (or update) the madadim.net/laws chat backend: S3 (laws.db) + DynamoDB (usage counters)
# + IAM role + Lambda (python3.13, zip) + Function URL. Idempotent: rerun after changing app.py,
# lawtools.py or laws.db.
#   bash chat/deploy.sh            code + config
#   bash chat/deploy.sh --db       also re-upload data/laws.db
# Reads ANTHROPIC_API_KEY from pipelines/laws/.env (gitignored); the key never touches the command line.
set -euo pipefail
cd "$(dirname "$0")/.."
REGION=eu-central-1
ACCT=$(aws sts get-caller-identity --query Account --output text)
FN=madadim-laws-chat
ROLE=madadim-laws-chat-role
TABLE=madadim-laws-chat-usage
BUCKET=madadim-laws-data-$ACCT-$REGION
export AWS_DEFAULT_REGION=$REGION
[ -f .env ] || { echo "Missing pipelines/laws/.env with ANTHROPIC_API_KEY (key from the madadim-laws workspace)"; exit 1; }

# --- S3 bucket + database
if ! aws s3api head-bucket --bucket "$BUCKET" 2>/dev/null; then
  aws s3api create-bucket --bucket "$BUCKET" --create-bucket-configuration LocationConstraint=$REGION >/dev/null
  aws s3api put-public-access-block --bucket "$BUCKET" --public-access-block-configuration \
    BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
  UPLOAD_DB=1
fi
if [ "${1:-}" = "--db" ] || [ "${UPLOAD_DB:-}" = 1 ]; then
  aws s3 cp data/laws.db "s3://$BUCKET/laws.db" --only-show-errors
  echo "uploaded laws.db"
fi

# --- DynamoDB usage counters (on demand, items expire via TTL)
if ! aws dynamodb describe-table --table-name $TABLE >/dev/null 2>&1; then
  aws dynamodb create-table --table-name $TABLE --billing-mode PAY_PER_REQUEST \
    --attribute-definitions AttributeName=pk,AttributeType=S --key-schema AttributeName=pk,KeyType=HASH >/dev/null
  aws dynamodb wait table-exists --table-name $TABLE
  aws dynamodb update-time-to-live --table-name $TABLE \
    --time-to-live-specification Enabled=true,AttributeName=expires >/dev/null
  echo "created table"
fi

# --- IAM role: logs, read the db object, update the counters
if ! aws iam get-role --role-name $ROLE >/dev/null 2>&1; then
  aws iam create-role --role-name $ROLE --assume-role-policy-document \
    '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"lambda.amazonaws.com"},"Action":"sts:AssumeRole"}]}' >/dev/null
  aws iam attach-role-policy --role-name $ROLE --policy-arn arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole
  NEW_ROLE=1
fi
aws iam put-role-policy --role-name $ROLE --policy-name access --policy-document "{\"Version\":\"2012-10-17\",\"Statement\":[
  {\"Effect\":\"Allow\",\"Action\":\"s3:GetObject\",\"Resource\":\"arn:aws:s3:::$BUCKET/laws.db\"},
  {\"Effect\":\"Allow\",\"Action\":[\"dynamodb:UpdateItem\",\"dynamodb:GetItem\"],\"Resource\":\"arn:aws:dynamodb:$REGION:$ACCT:table/$TABLE\"}]}"
[ "${NEW_ROLE:-}" = 1 ] && sleep 12  # a new role takes a few seconds before Lambda can assume it

# --- package: app + tools + parser + anthropic SDK built for Linux
rm -rf chat/build chat/build.zip && mkdir -p chat/build/vendor
python -m pip install -q anthropic --platform manylinux2014_x86_64 --python-version 3.13 \
  --only-binary=:all: --implementation cp --target chat/build
cp chat/app.py lawtools.py chat/build/ && cp vendor/wikitext.py chat/build/vendor/
(cd chat/build && python -c "import shutil; shutil.make_archive('../build', 'zip', '.')")

# --- environment (written to a temp file so the key is not on any command line)
ENVF=chat/.lambda_env.json
trap 'rm -f "$ENVF"' EXIT
python - "$ENVF" "$BUCKET" "$TABLE" <<'EOF'
import json, secrets, sys, subprocess
out, bucket, table = sys.argv[1:4]
key = next(l.split("=", 1)[1].strip().strip('"').strip("'") for l in open(".env", encoding="utf-8")
           if l.strip().startswith("ANTHROPIC_API_KEY="))
try:  # keep the IP salt stable across deploys
    cur = json.loads(subprocess.run(["aws", "lambda", "get-function-configuration", "--function-name",
        "madadim-laws-chat", "--query", "Environment.Variables", "--output", "json"],
        capture_output=True, text=True, check=True).stdout or "{}") or {}
except Exception:
    cur = {}
env = {"ANTHROPIC_API_KEY": key, "DB_BUCKET": bucket, "DB_KEY": "laws.db", "USAGE_TABLE": table,
       "IP_SALT": cur.get("IP_SALT") or secrets.token_hex(16),
       "MAX_PER_IP": cur.get("MAX_PER_IP", "30"), "MAX_DAY_USD": cur.get("MAX_DAY_USD", "3")}
json.dump({"Variables": env}, open(out, "w"))
EOF

# --- function
if aws lambda get-function --function-name $FN >/dev/null 2>&1; then
  aws lambda update-function-code --function-name $FN --zip-file fileb://chat/build.zip >/dev/null
  aws lambda wait function-updated --function-name $FN
  aws lambda update-function-configuration --function-name $FN --environment "file://$ENVF" \
    --timeout 180 --memory-size 1024 --ephemeral-storage Size=1024 >/dev/null
else
  aws lambda create-function --function-name $FN --runtime python3.13 --handler app.handler \
    --role "arn:aws:iam::$ACCT:role/$ROLE" --zip-file fileb://chat/build.zip --environment "file://$ENVF" \
    --timeout 180 --memory-size 1024 --ephemeral-storage Size=1024 --architectures x86_64 >/dev/null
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
  # aws-cli 2.27 lacks the flag, so boto3 (in .venv) adds it
  .venv/Scripts/python -c "import boto3; boto3.client('lambda', region_name='$REGION').add_permission(
    FunctionName='$FN', StatementId='public-invoke', Action='lambda:InvokeFunction', Principal='*',
    InvokedViaFunctionUrl=True)"
else
  aws lambda update-function-url-config --function-name $FN --cors "$CORS" >/dev/null
fi
echo "URL: $(aws lambda get-function-url-config --function-name $FN --query FunctionUrl --output text)"
