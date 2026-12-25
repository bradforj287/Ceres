# Audit retention

Finance audit joins historical orders on `legacy_status_code`. The
column must be kept indefinitely for audit purposes; do not drop it
even though the application no longer writes it.
