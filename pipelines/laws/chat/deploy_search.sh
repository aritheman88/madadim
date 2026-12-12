#!/usr/bin/env bash
# Deploy (or update) the madadim.net/laws full-text search: Lambda madadim-laws-search (python3.13, no
# dependencies beyond the runtime's boto3) + Function URL, reading data/laws_search.db from the chat's
# S3 bucket and counting searches per IP in the chat's DynamoDB table (run chat/deploy.sh once first).
#   bash chat/deploy_search.sh         code + config
#   bash chat/deploy_search.sh --db    also re-upload data/laws_search.db (after `build.py search`)
set -euo pipefail
cd "$(dirname "$0")/.."
REGION=eu-central-1
ACCT=$(aws sts get-caller-identity --query Account --output text)
FN=madadim-laws-search
ROLE=madadim-laws-search-role
TABLE=madadim-laws-chat-usage
BUCKET=madadim-laws-data-$ACCT-$REGION
export AWS_DEFAULT_REGION=$REGION

if [ "${1:-}" = "--db" ] || ! aws s3api head-object --bucket "$BUCKET" --key laws_search.db >/dev/null 2>&1; then
  aws s3 cp data/laws_search.db "s3://$BUCKET/laws_search.db" --only-show-errors
  echo "uploaded laws_search.db"
fi

if ! aws iam get-role --role-name $ROLE >/dev/null 2>&1; then
  aws iam create-role --role-name $ROLE --assume-role-policy-document \
    '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"lambda.amazonaws.com"},"Action":"sts:AssumeRole"}]}' >/dev/null
  aws iam attach-role-policy --role-name $ROLE --policy-arn arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole
  NEW_ROLE=1
fi
aws iam put-role-policy --role-name $ROLE --policy-name access --policy-document "{\"Version\":\"2012-10-17\",\"Statement\":[
  {\"Effect\":\"Allow\",\"Action\":\"s3:GetObject\",\"Resource\":\"arn:aws:s3:::$BUCKET/laws_search.db\"},
  {\"Effect\":\"Allow\",\"Action\":\"dynamodb:UpdateItem\",\"Resource\":\"arn:aws:dynamodb:$REGION:$ACCT:table/$TABLE\"}]}"
[ "${NEW_ROLE:-}" = 1 ] && sleep 12

rm -rf chat/build_search chat/build_search.zip && mkdir -p chat/build_search
cp chat/search_app.py textnorm.py chat/build_search/
(cd chat/build_search && python -c "import shutil; shutil.make_archive('../build_search', 'zip', '.')")

SALT=$(aws lambda get-function-configuration --function-name $FN --query 'Environment.Variables.IP_SALT' --output text 2>/dev/null || true)
[ -z "$SALT" ] || [ "$SALT" = None ] && SALT=$(python -c "import secrets; print(secrets.token_hex(16))")
ENV="Variables={DB_BUCKET=$BUCKET,DB_KEY=laws_search.db,USAGE_TABLE=$TABLE,IP_SALT=$SALT,MAX_PER_IP=1500}"
if aws lambda get-function --function-name $FN >/dev/null 2>&1; then
  aws lambda update-function-code --function-name $FN --zip-file fileb://chat/build_search.zip >/dev/null
  aws lambda wait function-updated --function-name $FN
  aws lambda update-function-configuration --function-name $FN --environment "$ENV" \
    --timeout 30 --memory-size 1024 --ephemeral-storage Size=1024 >/dev/null
else
  aws lambda create-function --function-name $FN --runtime python3.13 --handler search_app.handler \
    --role "arn:aws:iam::$ACCT:role/$ROLE" --zip-file fileb://chat/build_search.zip --environment "$ENV" \
    --timeout 30 --memory-size 1024 --ephemeral-storage Size=1024 --architectures x86_64 >/dev/null
fi
aws lambda wait function-updated --function-name $FN
aws lambda put-function-concurrency --function-name $FN --reserved-concurrent-executions 10 >/dev/null

CORS='AllowOrigins=https://madadim.net,http://127.0.0.1:8765,AllowMethods=POST,AllowHeaders=content-type,MaxAge=86400'
if ! aws lambda get-function-url-config --function-name $FN >/dev/null 2>&1; then
  aws lambda create-function-url-config --function-name $FN --auth-type NONE --cors "$CORS" >/dev/null
  aws lambda add-permission --function-name $FN --statement-id public-url --action lambda:InvokeFunctionUrl \
    --principal '*' --function-url-auth-type NONE >/dev/null
  .venv/Scripts/python -c "import boto3; boto3.client('lambda', region_name='$REGION').add_permission(
    FunctionName='$FN', StatementId='public-invoke', Action='lambda:InvokeFunction', Principal='*',
    InvokedViaFunctionUrl=True)"
else
  aws lambda update-function-url-config --function-name $FN --cors "$CORS" >/dev/null
fi
echo "URL: $(aws lambda get-function-url-config --function-name $FN --query FunctionUrl --output text)"
