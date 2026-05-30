#!/usr/bin/env bash
set -euo pipefail

###############################################################################
# deploy.sh - Guided deployment script for CUR Cost Spike Alerting
#
# This script interactively collects configuration, packages the Lambda
# function, creates an SNS topic, and deploys the CloudFormation stack.
###############################################################################

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TEMPLATE_FILE="${SCRIPT_DIR}/template.yaml"
HANDLER_FILE="${SCRIPT_DIR}/lambda/handler.py"
ZIP_FILE="${SCRIPT_DIR}/lambda.zip"
S3_KEY="lambda.zip"

# --- Helper functions --------------------------------------------------------

err() {
    echo "ERROR: $*" >&2
}

info() {
    echo "==> $*"
}

prompt() {
    local var_name="$1"
    local message="$2"
    local default="${3:-}"
    local value

    if [[ -n "${default}" ]]; then
        read -rp "${message} [${default}]: " value
        value="${value:-${default}}"
    else
        read -rp "${message}: " value
    fi

    if [[ -z "${value}" ]]; then
        err "A value is required for: ${message}"
        exit 1
    fi

    eval "${var_name}=\"${value}\""
}

# --- Prerequisite checks -----------------------------------------------------

info "Checking prerequisites..."

if ! command -v aws &> /dev/null; then
    err "AWS CLI is not installed. Please install it from https://aws.amazon.com/cli/"
    exit 1
fi

if ! aws sts get-caller-identity &> /dev/null; then
    err "AWS CLI is not configured or credentials are invalid. Run 'aws configure' to set up."
    exit 1
fi

if [[ ! -f "${TEMPLATE_FILE}" ]]; then
    err "CloudFormation template not found at ${TEMPLATE_FILE}"
    exit 1
fi

if [[ ! -f "${HANDLER_FILE}" ]]; then
    err "Lambda handler not found at ${HANDLER_FILE}"
    exit 1
fi

if ! command -v zip &> /dev/null; then
    err "'zip' utility is not installed. Please install it to package the Lambda function."
    exit 1
fi

info "Prerequisites OK."
echo ""

# --- Collect configuration ---------------------------------------------------

echo "Please provide the following deployment configuration:"
echo ""

prompt ATHENA_DATABASE    "Athena database name"
prompt ATHENA_TABLE       "Athena table name"
prompt S3_RESULTS         "S3 query results location (e.g. s3://my-bucket/athena-results/)"
prompt COST_THRESHOLD     "Cost threshold in USD" "500"
prompt NOTIFICATION_EMAIL "Notification email address"
prompt S3_CODE_BUCKET     "S3 bucket for Lambda code package"
prompt STACK_NAME         "CloudFormation stack name" "cur-cost-spike-alerting"

echo ""

# --- Display summary and confirm ---------------------------------------------

echo "============================================================"
echo "  Deployment Summary"
echo "============================================================"
echo ""
echo "  Athena Database:        ${ATHENA_DATABASE}"
echo "  Athena Table:           ${ATHENA_TABLE}"
echo "  S3 Results Location:    ${S3_RESULTS}"
echo "  Cost Threshold (USD):   ${COST_THRESHOLD}"
echo "  Notification Email:     ${NOTIFICATION_EMAIL}"
echo "  S3 Code Bucket:         ${S3_CODE_BUCKET}"
echo "  Stack Name:             ${STACK_NAME}"
echo ""
echo "  SNS Topic Name:         ${STACK_NAME}-notifications"
echo "  Lambda Code S3 Key:     ${S3_KEY}"
echo ""
echo "============================================================"
echo ""

read -rp "Proceed with deployment? (y/N): " CONFIRM
if [[ "${CONFIRM}" != "y" && "${CONFIRM}" != "Y" ]]; then
    echo "Deployment cancelled."
    exit 0
fi

echo ""

# --- Package Lambda function -------------------------------------------------

info "Packaging handler.py into lambda.zip..."

rm -f "${ZIP_FILE}"
(cd "${SCRIPT_DIR}/lambda" && zip -q "${ZIP_FILE}" handler.py) || {
    err "Failed to create lambda.zip"
    exit 1
}

info "Package created: ${ZIP_FILE}"

# --- Upload to S3 ------------------------------------------------------------

info "Uploading lambda.zip to s3://${S3_CODE_BUCKET}/${S3_KEY}..."

aws s3 cp "${ZIP_FILE}" "s3://${S3_CODE_BUCKET}/${S3_KEY}" || {
    err "Failed to upload lambda.zip to S3 bucket '${S3_CODE_BUCKET}'"
    exit 1
}

info "Upload complete."

# --- Create SNS topic and subscribe email ------------------------------------

SNS_TOPIC_NAME="${STACK_NAME}-notifications"

info "Creating SNS topic '${SNS_TOPIC_NAME}'..."

SNS_TOPIC_ARN=$(aws sns create-topic --name "${SNS_TOPIC_NAME}" --query 'TopicArn' --output text) || {
    err "Failed to create SNS topic '${SNS_TOPIC_NAME}'"
    exit 1
}

info "SNS topic created: ${SNS_TOPIC_ARN}"

info "Subscribing ${NOTIFICATION_EMAIL} to the topic..."

aws sns subscribe \
    --topic-arn "${SNS_TOPIC_ARN}" \
    --protocol email \
    --notification-endpoint "${NOTIFICATION_EMAIL}" > /dev/null || {
    err "Failed to subscribe '${NOTIFICATION_EMAIL}' to SNS topic"
    exit 1
}

info "Subscription request sent. Check your email to confirm the subscription."

# --- Deploy CloudFormation stack ---------------------------------------------

info "Deploying CloudFormation stack '${STACK_NAME}'..."

aws cloudformation deploy \
    --template-file "${TEMPLATE_FILE}" \
    --stack-name "${STACK_NAME}" \
    --capabilities CAPABILITY_IAM \
    --parameter-overrides \
        "AthenaDatabase=${ATHENA_DATABASE}" \
        "AthenaTable=${ATHENA_TABLE}" \
        "S3QueryResultsLocation=${S3_RESULTS}" \
        "CostThreshold=${COST_THRESHOLD}" \
        "LambdaCodeS3Bucket=${S3_CODE_BUCKET}" \
        "LambdaCodeS3Key=${S3_KEY}" \
        "SnsTopicArn=${SNS_TOPIC_ARN}" || {
    err "CloudFormation deployment failed for stack '${STACK_NAME}'"
    exit 1
}

info "Stack deployed successfully!"

# --- Display outputs ---------------------------------------------------------

echo ""
echo "============================================================"
echo "  Deployment Complete!"
echo "============================================================"
echo ""

OUTPUTS=$(aws cloudformation describe-stacks \
    --stack-name "${STACK_NAME}" \
    --query 'Stacks[0].Outputs' \
    --output table 2>/dev/null) || true

if [[ -n "${OUTPUTS}" ]]; then
    echo "Stack Outputs:"
    echo "${OUTPUTS}"
else
    echo "Stack '${STACK_NAME}' deployed. Use the following to view outputs:"
    echo "  aws cloudformation describe-stacks --stack-name ${STACK_NAME} --query 'Stacks[0].Outputs'"
fi

echo ""
echo "Next steps:"
echo "  1. Confirm the SNS email subscription (check your inbox)"
echo "  2. The Lambda function will run on schedule: rate(1 hour)"
echo "  3. You will receive an alert when MTD spend exceeds \$${COST_THRESHOLD}"
echo ""
