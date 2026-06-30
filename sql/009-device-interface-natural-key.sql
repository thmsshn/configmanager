-- Natural key for id-preserving interface reconciliation.
-- Required by INSERT ... ON CONFLICT (device_id, name) in inventory sync.
-- If this fails because duplicate rows already exist, merge duplicates manually
-- before applying the migration; do not delete rows referenced by link or
-- endpoint_network_attachment.
CREATE UNIQUE INDEX IF NOT EXISTS ux_device_interface_device_id_name
    ON device_interface (device_id, name);
