from commerce_hub.foundation.errors import HubError


def list_policy_metadata(manifest, families):
    rows = [r for r in manifest["knowledge"] if r["metadata"]["policyFamily"] in families]
    if len(rows) > manifest["policyRelease"]["metadataLimit"]:
        raise HubError("METADATA_LIMIT", 409)
    return rows
