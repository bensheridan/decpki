#!/usr/bin/env bash
set -euo pipefail
# Promote a device enrolment (feature 011): quorum-sign, promote with the
# administrator-attested zone, and regenerate the trust bundle. The device's
# key_kind / hardware_bound facts were derived at enrolment submit time and are
# carried from the request metadata into the identity record automatically.
#
# Usage: enrol-device.sh <request-id> --zone <ZoneName>
# shellcheck source=_common.sh
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

require_cmd decpki "Run: pip install -e . from the repo root"

REQUEST_ID="${1:?Usage: enrol-device.sh <request-id> --zone <ZoneName>}"
shift
ZONE=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --zone) ZONE="$2"; shift 2 ;;
        *) echo "Unknown flag: $1" >&2; exit 1 ;;
    esac
done
if [[ -z "$ZONE" ]]; then
    echo "ERROR: --zone is required (the promoting administrator attests the device's zone)." >&2
    exit 1
fi

REQUEST_FILE="${ENROLMENT_DIR}/${REQUEST_ID}.json"
if [[ ! -f "$REQUEST_FILE" ]]; then
    echo "ERROR: Request file not found: ${REQUEST_FILE}" >&2
    exit 1
fi

log "Signing with alpha validator..."
decpki enrol-sign --request "$REQUEST_FILE" --validator "${KEY_DIR}/alpha.key.json"

log "Signing with beta validator..."
decpki enrol-sign --request "$REQUEST_FILE" --validator "${KEY_DIR}/beta.key.json"

log "Promoting device enrolment ${REQUEST_ID} (zone=${ZONE})..."
decpki enrol-promote \
    --request "$REQUEST_FILE" \
    --validator "${KEY_DIR}/alpha.key.json" \
    --validator "${KEY_DIR}/beta.key.json" \
    --threshold 2 \
    --meta "zone=${ZONE}"

log "Regenerating trust bundle → ${BUNDLE_PATH}"
decpki bundle \
    --validator "${KEY_DIR}/alpha.key.json" \
    --validator "${KEY_DIR}/beta.key.json" \
    --validator "${KEY_DIR}/gamma.key.json" \
    --threshold 2 \
    --grace 24h \
    --out "${BUNDLE_PATH}"

log "Done. Device DID is now active in zone ${ZONE}."
