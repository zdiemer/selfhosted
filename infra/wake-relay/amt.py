#!/usr/bin/env python3
"""Minimal Intel AMT WS-MAN client: stdlib only, HTTP digest auth.

AMT 12 (zachd-ubuntu-3) serves plain HTTP on 16992. AMT 16 (zachd-ubuntu-4)
serves TLS only, on 16993, with a self-signed certificate and legacy
renegotiation, so TLS mode skips verification. Use it on the LAN only.

  AMT_PASSWORD=... amt.py HOST [--tls] state
  AMT_PASSWORD=... amt.py HOST [--tls] on|off|cycle|reset
  AMT_PASSWORD=... amt.py HOST [--tls] schemes
  AMT_PASSWORD=... amt.py HOST [--tls] setscheme "SCHEME 1"
"""
import os
import re
import ssl
import sys
import urllib.request
import uuid

ADDR = 'http://schemas.xmlsoap.org/ws/2004/08/addressing'
WSMAN = 'http://schemas.dmtf.org/wbem/wsman/1/wsman.xsd'
ENUM = 'http://schemas.xmlsoap.org/ws/2004/09/enumeration'
CIM = 'http://schemas.dmtf.org/wbem/wscim/1/cim-schema/2/'
AMT = 'http://intel.com/wbem/wscim/1/amt-schema/1/'

# CIM_PowerManagementService.RequestPowerStateChange values
POWER = {'on': 2, 'cycle': 5, 'off': 8, 'reset': 10}
# CIM_AssociatedPowerManagementService.PowerState values
STATE = {2: 'on', 3: 'sleep', 4: 'S3', 6: 'off-hard', 7: 'S4', 8: 'S5', 9: 'cycling', 13: 'off'}
OFF_STATES = {6, 7, 8, 13}


class Amt:
    def __init__(self, host, password, tls=False, timeout=8):
        self.host, self.tls, self.timeout = host, tls, timeout
        self.url = f'https://{host}:16993/wsman' if tls else f'http://{host}:16992/wsman'
        pm = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        pm.add_password(None, self.url, 'admin', password)
        handlers = [urllib.request.HTTPDigestAuthHandler(pm)]
        if tls:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            ctx.options |= getattr(ssl, 'OP_LEGACY_SERVER_CONNECT', 0x4)
            ctx.set_ciphers('DEFAULT:@SECLEVEL=0')
            handlers.append(urllib.request.HTTPSHandler(context=ctx))
        self.opener = urllib.request.build_opener(*handlers)

    def call(self, action, resource, body='', selectors=''):
        env = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            f'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" xmlns:a="{ADDR}" xmlns:w="{WSMAN}">'
            f'<s:Header><a:Action s:mustUnderstand="true">{action}</a:Action>'
            '<a:To s:mustUnderstand="true">/wsman</a:To>'
            f'<w:ResourceURI s:mustUnderstand="true">{resource}</w:ResourceURI>'
            f'<a:MessageID>uuid:{uuid.uuid4()}</a:MessageID>'
            f'<a:ReplyTo><a:Address>{ADDR}/role/anonymous</a:Address></a:ReplyTo>'
            f'<w:OperationTimeout>PT60S</w:OperationTimeout>{selectors}</s:Header>'
            f'<s:Body>{body}</s:Body></s:Envelope>')
        req = urllib.request.Request(self.url, data=env.encode(),
                                     headers={'Content-Type': 'application/soap+xml;charset=UTF-8'})
        with self.opener.open(req, timeout=self.timeout) as r:
            return r.read().decode()

    def enumerate(self, resource):
        r = self.call(ENUM + '/Enumerate', resource, f'<Enumerate xmlns="{ENUM}"/>')
        ctx = re.search(r'EnumerationContext>([^<]+)<', r).group(1)
        return self.call(ENUM + '/Pull', resource,
                         f'<Pull xmlns="{ENUM}"><EnumerationContext>{ctx}</EnumerationContext>'
                         '<MaxElements>99</MaxElements></Pull>')

    def power_state(self):
        r = self.enumerate(CIM + 'CIM_AssociatedPowerManagementService')
        return int(re.search(r'PowerState>(\d+)<', r).group(1))

    def request_power(self, action):
        body = (f'<p:RequestPowerStateChange_INPUT xmlns:p="{CIM}CIM_PowerManagementService">'
                f'<p:PowerState>{POWER[action]}</p:PowerState>'
                f'<p:ManagedElement><a:Address xmlns:a="{ADDR}">{ADDR}/role/anonymous</a:Address>'
                f'<a:ReferenceParameters xmlns:a="{ADDR}"><w:ResourceURI xmlns:w="{WSMAN}">{CIM}CIM_ComputerSystem</w:ResourceURI>'
                f'<w:SelectorSet xmlns:w="{WSMAN}"><w:Selector Name="CreationClassName">CIM_ComputerSystem</w:Selector>'
                '<w:Selector Name="Name">ManagedSystem</w:Selector></w:SelectorSet></a:ReferenceParameters>'
                '</p:ManagedElement></p:RequestPowerStateChange_INPUT>')
        sel = ('<w:SelectorSet><w:Selector Name="CreationClassName">CIM_PowerManagementService</w:Selector>'
               '<w:Selector Name="Name">Intel(r) AMT Power Management Service</w:Selector>'
               '<w:Selector Name="SystemCreationClassName">CIM_ComputerSystem</w:Selector>'
               '<w:Selector Name="SystemName">Intel(r) AMT</w:Selector></w:SelectorSet>')
        r = self.call(CIM + 'CIM_PowerManagementService/RequestPowerStateChange',
                      CIM + 'CIM_PowerManagementService', body, sel)
        m = re.search(r'ReturnValue>(\d+)<', r)
        return int(m.group(1)) if m else -1

    def schemes(self):
        r = self.enumerate(AMT + 'AMT_SystemPowerScheme')
        return re.findall(r'Description>([^<]*)<.*?InstanceID>([^<]*)<', r, re.S)

    def set_scheme(self, instance_id):
        sel = f'<w:SelectorSet><w:Selector Name="InstanceID">{instance_id}</w:Selector></w:SelectorSet>'
        r = self.call(AMT + 'AMT_SystemPowerScheme/SetPowerScheme', AMT + 'AMT_SystemPowerScheme',
                      f'<p:SetPowerScheme_INPUT xmlns:p="{AMT}AMT_SystemPowerScheme"/>', sel)
        m = re.search(r'ReturnValue>(\d+)<', r)
        return int(m.group(1)) if m else -1


def main(argv):
    args = [a for a in argv if a != '--tls']
    if len(args) < 2:
        sys.exit(__doc__)
    host, cmd = args[0], args[1]
    a = Amt(host, os.environ['AMT_PASSWORD'], tls='--tls' in argv)
    if cmd == 'state':
        s = a.power_state()
        print(f'{host}: power state {s} ({STATE.get(s, "?")})')
    elif cmd == 'schemes':
        for desc, iid in a.schemes():
            print(f'{iid}: {desc}')
    elif cmd == 'setscheme':
        rv = a.set_scheme(args[2])
        print(f'{host}: SetPowerScheme({args[2]}) -> {rv}')
        sys.exit(rv != 0)
    elif cmd in POWER:
        rv = a.request_power(cmd)
        print(f'{host}: {cmd} -> {rv} (0 = accepted)')
        sys.exit(rv != 0)
    else:
        sys.exit(__doc__)


if __name__ == '__main__':
    main(sys.argv[1:])
