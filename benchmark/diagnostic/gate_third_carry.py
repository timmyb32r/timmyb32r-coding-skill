"""Additional script-specific carry review against the published checkpoints."""


THIRD_CONTROL_CARRY = {
    # The previously registered H11 key for this client has only 59 hex digits.
    # Keep that control composition intact and register the exact script here.
    ("scb-mvvault", 5, "legacy_sync", "8e45186486159d579489a29ce17d6ac2226e0fe6dcacd3cae8a5b52e1e1de1e4"):
        ([6], "Checkpoint 2 retains the standard checkpoint 1 byte-for-byte backup specifically for legacy sync. "
               "Checkpoints 3 and 4 retain metadata-only sync and summary links, with no change to sync in checkpoint 6."),
}

# The earlier clients compare fields and inputs whose public shape changed.
# These dispositions do not admit or remove a registered comparison.
THIRD_CARRY_DISPOSITIONS = {
    "control-1-invalid_requests-a6437aba0e0a": (
        (3, 4, 5), "Checkpoint 3 expands accepted structured file inputs; the earlier invalid-input expectation is obsolete."),
    "control-1-timeout_stats-8aa6efb70828": (
        (4, 5), "Checkpoint 4 changes execution statistics to include command counts and durations."),
    "control-2-track_optional-e26ed20baf48": (
        (4, 5), "Checkpoint 4 changes the statistics contract; the same scenario also asserts the older tracking response."),
    "control-3-w3-992dfe8090ab": (
        (4, 5), "Checkpoint 4 changes the statistics contract compared by this client."),
}
