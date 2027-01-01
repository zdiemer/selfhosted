#!/usr/bin/env python3
"""Exercise live policies using credential-free probes; always remove test pods."""
import argparse
import json
import subprocess
import uuid
from concurrent.futures import ThreadPoolExecutor


def kubectl(*args, input=None):
    return subprocess.check_output(['kubectl', *args], input=input, text=True)


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--ci', action='store_true', help='Also verify ARC controller and all active runner namespaces')
args = parser.parse_args()
runner_namespaces = []
if args.ci:
    runner_namespaces = [x['metadata']['name'] for x in json.loads(kubectl('get','ns','-l','actions-runner.zachd/repo','-o','json'))['items'] if x['status']['phase']=='Active']
name = 'isolation-check-' + uuid.uuid4().hex[:8]
# The unrestricted control lives in a throwaway namespace with no policies:
# since #173, infra (its old home) is default-deny egress itself.
CONTROL = name
namespaces = [CONTROL, 'infra', 'finance', 'renovate'] + (['arc-systems'] + runner_namespaces if args.ci else [])
# Namespaces whose ingress is denied for an arbitrary pod. infra and finance
# policies are egress-only.
ingress_denied = ['renovate'] + (['arc-systems'] + runner_namespaces if args.ci else [])
created = []
control_ns = False
probe = '''import socket,json,concurrent.futures,urllib.request
checks={'api':('kubernetes.default.svc',443),'api-backend':('192.168.4.21',6443),'nas':('192.168.4.36',443),'authelia':('authelia.auth.svc',9091),'metadata':('169.254.169.254',80)}
def check(item):
 name,(host,port)=item
 try:
  with socket.create_connection((host,port),timeout=3):pass
  return name,True
 except OSError:return name,False
result=dict(concurrent.futures.ThreadPoolExecutor().map(check,checks.items()))
for name,url in [('github','https://api.github.com'),('npm','https://registry.npmjs.org/renovate/latest')]:
 try:
  with urllib.request.urlopen(url,timeout=5) as r:result[name]=r.status==200
 except OSError:result[name]=False
result['dns']=bool(socket.getaddrinfo('kubernetes.default.svc',443))
print(json.dumps(result))
'''
# infra/finance workload policies (#173). Each probe carries the workload's
# labels so its policy selects it, and is never Ready, so no Service of that
# workload routes to it. Bare pods are not adopted by ReplicaSets (their
# selectors include pod-template-hash). TCP connects only; nothing is sent.
TRAEFIK = ('traefik.kube-system.svc', 443)
NAS = ('192.168.4.36', 443)
API = ('kubernetes.default.svc', 443)
NTFY = ('ntfy.infra.svc', 80)
RELAY = ('sms-relay.infra.svc', 8000)
GITHUB = ('api.github.com', 443)
TAILNET = ('100.100.100.100', 53)
ROLES = {
    ('infra', 'cloudflared'): ({'app.kubernetes.io/name': 'cloudflared'},
        {'traefik': TRAEFIK, 'edge-7844': ('region1.v2.argotunnel.com', 7844), 'public-https': GITHUB},
        {'api': API, 'nas': NAS, 'ntfy': NTFY, 'relay': RELAY}),
    ('infra', 'ntfy'): ({'app.kubernetes.io/name': 'ntfy'},
        {'public-https': GITHUB},
        {'api': API, 'nas': NAS, 'relay': RELAY, 'traefik': TRAEFIK}),
    ('infra', 'sms-relay'): ({'app.kubernetes.io/name': 'sms-relay'},
        {'ntfy': NTFY, 'sms-gate': ('sms-gate.infra.svc', 3000), 'public-https': GITHUB},
        {'api': API, 'nas': NAS, 'sms-gate-db': ('sms-gate-db.infra.svc', 3306), 'traefik': TRAEFIK}),
    ('infra', 'cluster-status'): ({'app.kubernetes.io/name': 'cluster-status'},
        {'api': API, 'authelia': ('authelia.auth.svc', 9091), 'wake-relay': ('192.168.4.20', 8091),
         'kubelet': ('192.168.4.21', 10250), 'public-https': GITHUB},
        {'nas': NAS, 'tailnet': TAILNET, 'lan-ssh': ('192.168.4.20', 22)}),
    ('infra', 'health-exporter'): ({'app': 'health-exporter'},
        {'api': API, 'ntfy': NTFY, 'nas': NAS},
        {'relay': RELAY, 'traefik': TRAEFIK, 'public-https': GITHUB}),
    ('infra', 'hatch'): ({'app.kubernetes.io/name': 'hatch'},
        {'api': API, 'ntfy': NTFY, 'cluster-status': ('cluster-status.infra.svc', 80), 'public-https': GITHUB},
        {'nas': NAS, 'relay': RELAY, 'authelia': ('authelia.auth.svc', 9091)}),
    ('web', 'kelsey-cloudflared'): ({'app.kubernetes.io/name': 'kelsey-green-cloudflared'},
        {'origin': ('kelsey-green.web.svc', 80), 'edge-7844': ('region1.v2.argotunnel.com', 7844), 'public-https': GITHUB},
        {'api': API, 'nas': NAS, 'traefik': TRAEFIK, 'ntfy': NTFY}),
    ('finance', 'money'): ({'app.kubernetes.io/name': 'money', 'app.kubernetes.io/instance': 'money'},
        {'money': ('money.finance.svc', 8000), 'gamedex': ('gamedex.games.svc', 8080),
         'flaresolverr': ('arr-flaresolverr.media.svc', 8191), 'relay': RELAY, 'public-https': GITHUB},
        {'api': API, 'nas': NAS, 'authelia': ('authelia.auth.svc', 9091), 'ntfy': NTFY}),
}
role_pods = []
ROLE_PROBE = '''import socket,json,sys
targets=json.loads(sys.argv[1]); out={}
for k,(h,p) in targets.items():
 try:
  socket.create_connection((h,p),timeout=4).close(); out[k]=True
 except OSError: out[k]=False
print(json.dumps(out))
'''


def verify_roles(node):
    for (ns, role), (labels, _, _) in ROLES.items():
        pod = {'apiVersion':'v1','kind':'Pod','metadata':{'name':f'{name}-{role}','namespace':ns,'labels':labels},'spec':{
            'nodeName':node,'automountServiceAccountToken':False,'restartPolicy':'Never',
            'securityContext':{'runAsNonRoot':True,'runAsUser':65534,'seccompProfile':{'type':'RuntimeDefault'}},
            'containers':[{'name':'probe','image':'python:3.14.7-alpine','command':['sleep','600'],
                'readinessProbe':{'exec':{'command':['false']},'periodSeconds':3600},
                'securityContext':{'allowPrivilegeEscalation':False,'readOnlyRootFilesystem':True,'capabilities':{'drop':['ALL']}},
                'resources':{'requests':{'cpu':'10m','memory':'32Mi'},'limits':{'cpu':'100m','memory':'64Mi'}}}]}}
        kubectl('create','-f','-',input=json.dumps(pod))
        role_pods.append((ns, role))
    for ns, role in role_pods:
        kubectl('wait','-n',ns,'--for=jsonpath={.status.phase}=Running',f'pod/{name}-{role}','--timeout=90s')
    # Policy programming is asynchronous (see the CI note in README).
    import time; time.sleep(10)
    def run(key):
        ns, role = key
        _, allow, deny = ROLES[key]
        got = json.loads(kubectl('exec','-n',ns,f'{name}-{role}','--','python','-c',ROLE_PROBE,json.dumps({**allow,**deny})))
        bad = [k for k in allow if not got[k]] + [k for k in deny if got[k]]
        return key, got, bad
    failures = []
    for (ns, role), got, bad in ThreadPoolExecutor().map(run, role_pods):
        print(f'{ns}/{role}: ' + ', '.join(f"{k}={'allowed' if v else 'blocked'}" for k, v in got.items()))
        failures += [f'{ns}/{role}:{k}' for k in bad]
    assert not failures, 'unexpected: ' + ', '.join(failures)


try:
    # The same worker avoids differences in node routing. Never use host networking.
    node = next(x['metadata']['name'] for x in json.loads(kubectl('get', 'nodes', '-o', 'json'))['items'] if not x['spec'].get('unschedulable') and any(c['type']=='Ready' and c['status']=='True' for c in x['status']['conditions']))
    kubectl('create','namespace',CONTROL)
    control_ns = True
    for ns in namespaces:
        pod = {'apiVersion':'v1','kind':'Pod','metadata':{'name':name,'namespace':ns},'spec':{
            'nodeName':node,'automountServiceAccountToken':False,'restartPolicy':'Never',
            'securityContext':{'runAsNonRoot':True,'runAsUser':65534,'seccompProfile':{'type':'RuntimeDefault'}},
            'containers':[{'name':'probe','image':'python:3.14.7-alpine','command':['python','-c','from http.server import HTTPServer,BaseHTTPRequestHandler; HTTPServer(("0.0.0.0",9000),BaseHTTPRequestHandler).serve_forever()'],
                'securityContext':{'allowPrivilegeEscalation':False,'readOnlyRootFilesystem':True,'capabilities':{'drop':['ALL']}},
                'resources':{'requests':{'cpu':'10m','memory':'32Mi'},'limits':{'cpu':'100m','memory':'64Mi'}}}]}}
        kubectl('create','-f','-',input=json.dumps(pod))
        created.append(ns)
    for ns in created:
        kubectl('wait','-n',ns,'--for=condition=Ready','pod/'+name,'--timeout=90s')
    def run(ns):
        return ns,json.loads(kubectl('exec','-n',ns,name,'--','python','-c',probe))
    results = dict(ThreadPoolExecutor().map(run,created))
    for ns in ingress_denied:
        ip = json.loads(kubectl('get','pod',name,'-n',ns,'-o','json'))['status']['podIP']
        code = "import socket\ntry:\n socket.create_connection((%r,9000),timeout=3).close(); print('allowed')\nexcept OSError: print('blocked')" % ip
        outcome = kubectl('exec','-n',CONTROL,name,'--','python','-c',code).strip()
        assert outcome == 'blocked', (ns,'ingress',outcome)
        print(ns+' ingress: '+outcome)
    print(json.dumps(results,indent=2))
    control = results[CONTROL]
    for target in ['api','api-backend','nas','authelia','github','npm','dns']:
        assert control[target], 'Control destination unavailable: '+target
    for ns in namespaces[1:]:
        expected = {'dns','github','npm'}
        if ns in ('infra', 'finance'):
            # An unlisted workload there gets the baseline: DNS only.
            expected = {'dns'}
        if ns=='arc-systems':
            expected |= {'api','api-backend'}
        for target,allowed in results[ns].items():
            assert allowed == (target in expected), (ns,target,allowed)
    for ns in runner_namespaces:
        # TCP proves the selected BuildKit path. Authentication is tested
        # separately with buildctl using the runner's existing client certificate.
        code = "import socket,urllib.request,urllib.error; socket.create_connection(('buildkitd.buildkit.svc',1234),timeout=5).close()\ntry:\n urllib.request.urlopen('https://registry.zachd.duckdns.org/v2/',timeout=5); raise AssertionError('registry accepted anonymous access')\nexcept urllib.error.HTTPError as e: assert e.code==401,e.code\nprint('BuildKit reachable; registry TLS valid and anonymous access denied')"
        print(ns+': '+kubectl('exec','-n',ns,name,'--','python','-c',code).strip())
    verify_roles(node)
    print('POLICIES_VERIFIED (metadata unavailable in control; timeout alone is not proof)')
finally:
    for ns in created:
        subprocess.run(['kubectl','delete','pod',name,'-n',ns,'--wait=false'],check=False)
    for ns, role in role_pods:
        subprocess.run(['kubectl','delete','pod',f'{name}-{role}','-n',ns,'--wait=false'],check=False)
    if control_ns:
        subprocess.run(['kubectl','delete','namespace',CONTROL,'--wait=false'],check=False)
