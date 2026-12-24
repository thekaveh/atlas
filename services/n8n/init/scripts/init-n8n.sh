#!/bin/sh
set -eu

# n8n opens this file at every start and exits when it is missing, even when
# N8N_OWNER_MANAGED is off. The accepted values match n8n's own parser.
case "${N8N_OWNER_MANAGED:-true}" in
  [Tt][Rr][Uu][Ee]|1)
    node /scripts/hash-owner-password.js
    ;;
  *)
    : > /home/node/.n8n/atlas-owner-password.hash
    echo "n8n-init: N8N_OWNER_MANAGED is off; Atlas does not manage the n8n owner."
    ;;
esac

echo "n8n-init: Starting locked community package installation..."
if [ ! -x /scripts/install-nodes.sh ]; then
  echo "n8n-init: ERROR - install-nodes.sh is missing or not executable."
  exit 1
fi

/scripts/install-nodes.sh
echo "n8n-init: Community package installation completed successfully."
