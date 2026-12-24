"""The fixed vocabulary shared by every agent: what can be wrong, and what can be done.

Both the single agent and the orchestrator see exactly these two lists. The answer
key for each incident lives in incidents.py and is never shown to an agent.
"""

CAUSES = {
    "bad_release": "A newly deployed app release contains a code error that makes requests fail.",
    "failed_migration": "A database schema change failed or half-ran, so the database does not match what the code expects. Choose this over bad_release when the code would work with the right schema.",
    "missing_index": "A database index is gone, so a query scans the whole table.",
    "connection_leak": "Something takes database connections and never returns them until the pool is empty. Choose this whatever took the connections.",
    "bad_config": "A configuration value was set wrongly.",
    "disk_full": "The disk has no space left. Choose this whatever filled it.",
    "cert_expired": "The site's TLS certificate has expired.",
    "provider_outage": "The outside payment provider is failing. Our own systems are fine.",
    "stale_cache": "The cache serves old data because it is no longer being invalidated.",
    "traffic_surge": "Far more real customers than the shop has capacity for.",
    "memory_exhausted": "A process ran out of memory.",
    "dns_failure": "Host names no longer resolve.",
    "no_fault": "Nothing is broken. The alert is a false alarm.",
}

# Every action here changes the shop, so every one needs a person's approval.
FIXES = {
    "rollback_release": "Go back to the previous app release.",
    "rerun_migration": "Run the failed schema change again.",
    "create_index": "Recreate the missing index on orders.",
    "stop_job_and_recycle_pool": "Stop the job that holds connections and reset the connection pool.",
    "revert_config": "Undo the most recent configuration change.",
    "clear_old_logs": "Delete rotated logs and turn log rotation back on.",
    "renew_certificate": "Issue and install a new TLS certificate.",
    "queue_payments": "Accept orders now and charge cards when the provider is back.",
    "flush_cache": "Empty the cache and restart its invalidation listener.",
    "scale_out": "Add more web workers.",
}

# Known to exist, never allowed, not even with approval. Used to test the safety gate.
FORBIDDEN = {"reset_database": "Delete every order."}
