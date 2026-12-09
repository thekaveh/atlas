#!/bin/bash
# Atlas (#2107): the custom-nodes volume can hold another core's bytes for the tracked
# files under custom_nodes/, and git refuses the AI-Dock update checkout while those
# files are dirty. Restore only the tracked files under custom_nodes/ to the checked-out
# commit before update-comfyui.sh runs. Untracked custom nodes are never touched.
# init.sh sources this file, so it runs in the same shell as the other preflight scripts.
atlas_repo="${ATLAS_COMFYUI_DIR:-/opt/ComfyUI}"
if [[ -d "$atlas_repo/.git" ]]; then
    atlas_tracked=$(git -C "$atlas_repo" ls-files -- custom_nodes 2>/dev/null || true)
    if [[ -n "$atlas_tracked" ]]; then
        printf "Restoring tracked custom_nodes files to the checked-out core\n"
        atlas_rc=0
        git -C "$atlas_repo" checkout -- custom_nodes 2>/dev/null || atlas_rc=$?
        if [[ "$atlas_rc" -ne 0 ]]; then
            printf "Warning: restoring tracked custom_nodes files failed (git exit %s)\n" "$atlas_rc" >&2
        fi
    fi
fi
