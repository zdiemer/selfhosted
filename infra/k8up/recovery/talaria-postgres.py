#!/usr/bin/env python3
"""Create an isolated, non-networked PostgreSQL restore drill from an explicit snapshot."""
import argparse
import json
import re
import subprocess

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('snapshot', help='full restic snapshot ID from talaria-dump.pgdump')
p.add_argument('--archive', choices=['/talaria-dump.pgdump', '/dump/talaria-dump.pgdump'], default='/dump/talaria-dump.pgdump')
p.add_argument('--name', default='talaria-postgres-recovery')
p.add_argument('--storage-class', default='truenas-iscsi', help='scratch storage class')
p.add_argument('--node', help='optional scratch node hostname, useful with local-path storage')
p.add_argument('--user-tables', metavar='SNAPSHOT',
               help='also load this talaria-user-tables snapshot over the restore, as README.md describes')
p.add_argument('--size', default='400Gi', help='scratch claim size')
p.add_argument('--hours', type=int, default=6, help='job deadline')
p.add_argument('--apply', action='store_true')
a = p.parse_args()
if not re.fullmatch('[a-f0-9]{64}', a.snapshot) or not re.fullmatch('[a-z][a-z0-9-]{0,45}', a.name):
    p.error('Use a full snapshot ID and a DNS-safe job name')
if a.user_tables and not re.fullmatch('[a-f0-9]{64}', a.user_tables):
    p.error('Use a full snapshot ID for --user-tables')
if not re.fullmatch('[1-9][0-9]{0,4}Gi', a.size):
    p.error('Use a size in Gi, such as 700Gi')
USER_ARCHIVE = '/dump/talaria-user-tables.pgdump'
labels = {'app.kubernetes.io/name': 'postgres-recovery', 'recovery-drill': a.name}
meta = {'name': a.name, 'namespace': 'talaria', 'labels': labels}
security = {'allowPrivilegeEscalation': False, 'capabilities': {'drop':['ALL']}, 'readOnlyRootFilesystem': True}
script = r'''set -eu
export PGDATA=/work/pgdata PGHOST=/tmp PGUSER=postgres
initdb -U postgres --auth-local=trust --auth-host=reject >/tmp/init.log
pg_ctl -l /tmp/postgres.log -o "-c listen_addresses='' -c unix_socket_directories=/tmp -c max_wal_size=4GB -c shared_buffers=256MB" start
trap 'pg_ctl -m fast stop >/dev/null' EXIT
createdb recovery
pg_restore --list /work/talaria-dump.pgdump >/work/archive.list
printf 'Archive entries: '; wc -l </work/archive.list
pg_restore --exit-on-error --no-owner --no-acl --jobs=4 -d recovery /work/talaria-dump.pgdump
psql -X -v ON_ERROR_STOP=1 -d recovery -c "SELECT count(*) AS restored_tables FROM pg_tables WHERE schemaname='public';"
# Refresh table statistics and check restored index validity.
psql -X -v ON_ERROR_STOP=1 -d recovery -c 'ANALYZE;'
psql -X -v ON_ERROR_STOP=1 -d recovery -c 'SELECT 1 / CASE WHEN EXISTS (SELECT 1 FROM pg_index WHERE NOT indisvalid OR NOT indisready) THEN 0 ELSE 1 END AS valid_restored_indexes;'
psql -X -v ON_ERROR_STOP=1 -d recovery -c 'SELECT 1 / CASE WHEN EXISTS (SELECT 1 FROM pg_constraint WHERE NOT convalidated) THEN 0 ELSE 1 END AS valid_restored_constraints;'
psql -X -v ON_ERROR_STOP=1 -d recovery -c 'SELECT 1 / CASE WHEN EXISTS (SELECT 1 FROM auction_items) THEN 1 ELSE 0 END AS auction_items_present;'
psql -X -v ON_ERROR_STOP=1 -d recovery -c "SELECT count(*) AS restored_auction_items FROM auction_items;"
psql -X -v ON_ERROR_STOP=1 -d recovery -c "SELECT pg_size_pretty(pg_database_size('recovery')) AS restored_size;"
echo RESTORE_VERIFIED
'''
# The README's recovery of newer user data. Tables in the daily dump that a table
# outside it references (IGDB, scraper_sources) keep the full restore's rows, since
# TRUNCATE cannot empty them. The rest are truncated and loaded data-only. Rows
# pointing at a table the load did not refresh (alerts and follows of listings
# newer than the full dump) are dropped and counted, then every foreign key
# touching the loaded tables is re-added, which re-checks each row.
user_script = r'''
pg_restore --list /work/dump/talaria-user-tables.pgdump >/work/user-archive.list
dumped=$(grep -E '^[0-9]+; [0-9]+ [0-9]+ TABLE DATA public ' /work/user-archive.list | awk '{print $(NF-1)}' | sort -u)
for t in $dumped; do printf '%s\n' "$t" | grep -Eqx '[a-z_][a-z0-9_]*' || { echo "unexpected table name"; exit 1; }; done
quoted() { echo $1 | sed "s/\([a-z0-9_]*\)/'\1'/g; s/ /,/g"; }
fks="SELECT conrelid::regclass::text c, confrelid::regclass::text p FROM pg_constraint WHERE contype = 'f' AND conparentid = 0"
held=$(psql -X -At -v ON_ERROR_STOP=1 -d recovery -c "WITH RECURSIVE dump(t) AS (SELECT unnest(ARRAY[$(quoted "$dumped")])), fk AS ($fks), held(t) AS (SELECT p FROM fk WHERE p IN (SELECT t FROM dump) AND c NOT IN (SELECT t FROM dump) UNION SELECT fk.p FROM fk JOIN held ON fk.c = held.t WHERE fk.p IN (SELECT t FROM dump)) SELECT string_agg(t, ' ' ORDER BY t) FROM held")
tables=$(for t in $dumped; do case " $held " in *" $t "*) ;; *) echo "$t" ;; esac; done)
echo "Kept from the full restore: ${held:-none}"
printf 'User tables loaded: '; echo "$tables" | wc -w
list=$(quoted "$tables")
awk -v keep=" $(echo $tables) " '/ TABLE DATA public / { if (index(keep, " " $(NF-1) " ") == 0) next } / (TABLE DATA|SEQUENCE SET) public / { print }' /work/user-archive.list >/work/user-data.list
psql -X -v ON_ERROR_STOP=1 -d recovery -c "TRUNCATE $(echo $tables | sed 's/ /, /g');"
pg_restore --exit-on-error --data-only --disable-triggers --no-owner --no-acl -L /work/user-data.list -d recovery /work/dump/talaria-user-tables.pgdump
psql -X -At -v ON_ERROR_STOP=1 -d recovery -c "SELECT format('WITH gone AS (DELETE FROM %s c WHERE %s AND NOT EXISTS (SELECT 1 FROM %s p WHERE %s) RETURNING 1) SELECT %L, count(*) FROM gone;', k.conrelid::regclass, string_agg(format('c.%I IS NOT NULL', ca.attname), ' AND '), k.confrelid::regclass, string_agg(format('p.%I = c.%I', pa.attname, ca.attname), ' AND '), k.conname) FROM pg_constraint k CROSS JOIN LATERAL unnest(k.conkey, k.confkey) AS u(ck, pk) JOIN pg_attribute ca ON ca.attrelid = k.conrelid AND ca.attnum = u.ck JOIN pg_attribute pa ON pa.attrelid = k.confrelid AND pa.attnum = u.pk WHERE k.contype = 'f' AND k.conparentid = 0 AND k.conrelid::regclass::text IN ($list) AND k.confrelid::regclass::text NOT IN ($list) GROUP BY k.oid, k.conrelid, k.confrelid, k.conname ORDER BY k.conname" >/work/user-orphans.sql
echo 'Rows dropped for pointing past the full restore:'
psql -X -At -F ' ' -1 -v ON_ERROR_STOP=1 -d recovery -f /work/user-orphans.sql
psql -X -At -v ON_ERROR_STOP=1 -d recovery -c "SELECT format('ALTER TABLE %s DROP CONSTRAINT %I, ADD CONSTRAINT %I %s;', conrelid::regclass, conname, conname, pg_get_constraintdef(oid)) FROM pg_constraint WHERE contype = 'f' AND conparentid = 0 AND (conrelid::regclass::text IN ($list) OR confrelid::regclass::text IN ($list)) ORDER BY 1" >/work/user-fks.sql
printf 'Foreign keys re-checked: '; wc -l </work/user-fks.sql
psql -X -q -1 -v ON_ERROR_STOP=1 -d recovery -f /work/user-fks.sql
psql -X -At -v ON_ERROR_STOP=1 -d recovery -c "SELECT string_agg(format('SELECT %L, count(*) FROM %I', t, t), ' UNION ALL ' ORDER BY t) FROM unnest(ARRAY[$list]) t" >/work/user-counts.sql
psql -X -At -F ' ' -v ON_ERROR_STOP=1 -d recovery -f /work/user-counts.sql
echo USER_TABLES_VERIFIED
'''
if a.user_tables:
    script += user_script
archive_local = '/work' + a.archive
script = script.replace('/work/talaria-dump.pgdump', archive_local)
restore = f'restic --no-lock --no-cache restore {a.snapshot} --target /work --include {a.archive}; chown 70:70 {archive_local}; chmod 600 {archive_local}'
if a.user_tables:
    user_local = '/work' + USER_ARCHIVE
    restore += f'; restic --no-lock --no-cache restore {a.user_tables} --target /work --include {USER_ARCHIVE}; chown 70:70 {user_local}; chmod 600 {user_local}'
objects = [
    {'apiVersion':'v1','kind':'PersistentVolumeClaim','metadata':{**meta,'annotations':{'k8up.io/backup':'false'}},'spec':{'accessModes':['ReadWriteOnce'],'storageClassName':a.storage_class,'resources':{'requests':{'storage':a.size}}}},
    {'apiVersion':'networking.k8s.io/v1','kind':'NetworkPolicy','metadata':meta,'spec':{'podSelector':{'matchLabels':labels},'policyTypes':['Ingress','Egress'],'ingress':[],'egress':[]}},
    {'apiVersion':'batch/v1','kind':'Job','metadata':meta,'spec':{'backoffLimit':0,'activeDeadlineSeconds':a.hours * 3600,'template':{'metadata':{'labels':labels},'spec':{
        'automountServiceAccountToken':False,'restartPolicy':'Never',
        'securityContext':{'fsGroup':70,'seccompProfile':{'type':'RuntimeDefault'}},
        'initContainers':[{'name':'restore-archive','image':'restic/restic:0.19.1',
            'command':['/bin/sh','-ec',restore],
            'env':[{'name':'RESTIC_REPOSITORY','value':'/repo'},{'name':'RESTIC_PASSWORD_FILE','value':'/credentials/password'}],
            'securityContext':{**security,'capabilities':{'drop':['ALL'],'add':['CHOWN','FOWNER','DAC_READ_SEARCH']}},
            'resources':{'requests':{'cpu':'100m','memory':'256Mi'},'limits':{'cpu':'1','memory':'1Gi'}},
            'volumeMounts':[{'name':'work','mountPath':'/work'},{'name':'repo','mountPath':'/repo','readOnly':True},{'name':'password','mountPath':'/credentials','readOnly':True},{'name':'tmp','mountPath':'/tmp'}]}],
        'containers':[{'name':'postgres','image':'postgres:15.19-alpine','command':['sh','-ec',script],
            'securityContext':{**security,'runAsUser':70,'runAsGroup':70,'runAsNonRoot':True},
            'resources':{'requests':{'cpu':'500m','memory':'1Gi'},'limits':{'cpu':'4','memory':'4Gi'}},
            'volumeMounts':[{'name':'work','mountPath':'/work'},{'name':'tmp','mountPath':'/tmp'}]}],
        'volumes':[{'name':'work','persistentVolumeClaim':{'claimName':a.name}},
                   {'name':'repo','persistentVolumeClaim':{'claimName':'k8up-restic-repo','readOnly':True}},
                   {'name':'password','secret':{'secretName':'k8up-restic-password','defaultMode':0o400}},
                   {'name':'tmp','emptyDir':{}}]
    }}}}
]
if a.node:
    objects[-1]['spec']['template']['spec']['nodeSelector'] = {'kubernetes.io/hostname': a.node}
if a.apply:
    # Never reset/reuse a drill's database volume; a second run needs a new name.
    found = subprocess.run(['kubectl','get','pvc',a.name,'-n','talaria','--ignore-not-found','-o','name'],check=True,capture_output=True,text=True)
    if found.stdout.strip():
        raise SystemExit('Scratch PVC already exists; inspect it and use a new drill name')
    subprocess.run(['kubectl','create','-f','-'],input=json.dumps({'apiVersion':'v1','kind':'List','items':objects}).encode(),check=True)
else:
    print(json.dumps({'apiVersion':'v1','kind':'List','items':objects},indent=2))
