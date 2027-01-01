"""Shared routing for activation and subsequent dashboard upgrades."""

# The only rules that reach the owner's phone. A page means something is down
# or about to break and will not fix itself: an outage, data at risk, failing
# hardware, or a hard deadline. Everything else (workload churn, OOMs, Job and
# CronJob trouble, 5xx, pipeline health, Arr, CrowdSec, the messaging gateway)
# still evaluates and shows on the dashboards, but does not notify. A rule is
# quiet unless it is listed here, so a new rule has to earn its way onto a phone.
PAGE = {
    'sh-node-notready',            # node down 10 min
    'sh-probe-down',               # public hostname down 10 min
    'sh-tunnel-down',              # every public route down
    'sh-cluster-telemetry-missing',  # the whole home cluster went dark
    'sh-node-disk',                # root filesystem filling
    'sh-pvc-full',                 # volume filling; local-path cannot grow
    'sh-postgres-ssd-disk',        # Talaria's database disk filling
    'sh-backup-freshness',         # weekly backup overdue
    'sh-talaria-db-backup-overdue',  # Talaria's pg_dump overdue
    'sh-node-nvme-temperature',    # hardware overheating
    'sh-cert-expiring',            # TLS deadline
    'sh-credential-expiring',      # provider API token deadline
    'sh-nas-pool-degraded',        # NAS disk lost: one more from no redundancy
}
# Confirmed ntfy outage goes by email, since ntfy cannot carry it.
EMAIL = 'sh-ntfy-unreachable'


def notification_settings(rule, config):
    if not config['enabled'] or rule['uid'] not in PAGE | {EMAIL}:
        return {'receiver': 'unwired'}
    settings = {k: config[k] for k in
                ('receiver', 'group_wait', 'group_interval', 'repeat_interval')}
    if rule['uid'] == EMAIL:
        settings['receiver'] = 'notification-path-email'
        return settings
    settings['group_by'] = ['grafana_folder', 'alertname']
    return settings
