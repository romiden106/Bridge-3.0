import tempfile, shutil, os, subprocess, sys, time, urllib.request, urllib.error, json, pathlib, socket

src = pathlib.Path(__file__).resolve().parents[1] / 'desktop'
with tempfile.TemporaryDirectory() as td:
    d = pathlib.Path(td) / 'GB'
    shutil.copytree(src, d, ignore=shutil.ignore_patterns('__pycache__', 'config.json', 'transfers.sqlite3', 'devices.json', 'vault.json', 'logs', 'Drops'))
    port = 18765
    udp_in_port = 18767
    base = f'http://127.0.0.1:{port}'
    env = {**os.environ, 'GB_PORT': str(port), 'GB_UDP_PORT': '18766', 'GB_INPUT_PORT': str(udp_in_port), 'GB_NO_TRAY': '1', 'GB_NO_DOCK': '1'}
    p = None

    def start():
        global p
        p = subprocess.Popen([sys.executable, 'launcher.py', '--headless'], cwd=d, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for _ in range(70):
            try:
                if req('/api/health')[1]['ok']:
                    return
            except OSError:
                pass
            if p.poll() is not None:
                raise RuntimeError(p.stdout.read().decode())
            time.sleep(0.1)
        raise RuntimeError('Server did not start')

    def req(path, data=None, token=None, headers=None):
        h = dict(headers or {})
        if token:
            h['Authorization'] = 'Bearer ' + token
        if isinstance(data, dict):
            h['Content-Type'] = 'application/json'
            data = json.dumps(data).encode()
        r = urllib.request.Request(base + path, data=data, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=10) as f:
                b = f.read()
                return f.status, json.loads(b) if 'json' in f.headers.get('Content-Type', '') else b
        except urllib.error.HTTPError as e:
            b = e.read()
            return e.code, json.loads(b) if 'json' in e.headers.get('Content-Type', '') else b

    def ok(path, data=None, token=None, headers=None):
        code, r = req(path, data, token, headers)
        assert code == 200, (path, code, r)
        return r

    def pair(name, profile):
        code = ok('/api/pair/rotate', {'profile': profile})['code']
        host = ok('/api/health')['id']
        r = ok('/api/pair/exchange', {'code': code, 'device_name': name, 'host_id': host, 'device_id': name})
        assert req('/api/pair/exchange', {'code': code, 'device_name': 'duplicate'})[0] == 401
        return r['device_id'], r['token']

    try:
        start()
        health = ok('/api/health')
        assert str(health['app_version']).startswith('6.'), health
        assert b'Dynamic Island' in ok('/island')
        assert b'GlassBridge Edge Dock' in ok('/dock')
        print('PASS V6 startup, health, Dynamic Island & Edge Dock routes')

        assert b'<svg' in ok('/api/qr.svg')
        assert req('/api/info', token='bad')[0] == 401
        assert req('/api/info', headers={'Origin': 'http://evil.example'})[0] == 403
        a, ta = pair('GT7', 'personal')
        b, tb = pair('S24', 'studio')
        assert ok('/api/info', token=ta)['permissions']['clipboard']
        assert not ok('/api/info', token=tb)['permissions']['clipboard']
        assert req('/api/config', {}, tb)[0] == 403
        print('PASS QR, one-time code, device permissions, origin gate')

        # V6 UDP Input
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.sendto(json.dumps({'token': ta, 'type': 'move', 'dx': 10.5, 'dy': -3.2}).encode(), ('127.0.0.1', udp_in_port))
        s.close()
        time.sleep(0.15)
        assert ok('/api/tunnel/status')['input_events'] >= 1
        print('PASS V6 120Hz authenticated UDP input engine')

        # V6 Phone Telemetry, Commands & Handoff
        assert ok('/api/phone/telemetry', {'battery': 84, 'charging': True, 'volume': 70, 'bg_clip_ready': True}, token=ta)['ok']
        assert ok('/api/phone/telemetry')['telemetry'][a]['battery'] == 84
        assert ok('/api/phone/command', {'action': 'find_phone', 'device_id': a})['ok']
        assert ok('/api/handoff', {'url': 'https://example.com/demo'}, token=ta)['ok']
        print('PASS V6 phone telemetry, remote commands & URL handoff')

        # V6 Dynamic Island Notifications, OTP exclusion, Quick Reply & Dismiss
        ok('/api/config', {'otp_forwarding': True})
        nres = ok('/api/phone/notify', {'app': 'Messages', 'title': 'Bank', 'text': 'Your OTP code is 739104', 'preview': True, 'key': 'k_otp', 'can_reply': True}, token=ta)
        assert nres['otp_detected'] is True
        assert len(ok('/api/phone/notifications')['items']) == 0
        ok('/api/phone/notify', {'app': 'WhatsApp', 'title': 'Rohan', 'text': 'Ready for studio?', 'preview': True, 'key': 'k_wa', 'can_reply': True}, token=ta)
        assert len(ok('/api/phone/notifications')['items']) == 1
        assert ok('/api/phone/reply', {'key': 'k_wa', 'text': 'On my way', 'device_id': a})['ok']
        assert ok('/api/phone/dismiss', {'key': 'k_wa', 'device_id': a})['ok']
        assert len(ok('/api/phone/notifications')['items']) == 0
        print('PASS V6 Dynamic Island notifications, OTP security, quick reply & dismissal')

        # V6 Glass, Resize, Volume, Brightness & Low Power
        assert ok('/api/ui/glass', {'glass_mode': 'acrylic', 'glass_opacity': 0.90})['ok']
        assert ok('/api/ui/resize', {'size': 'mini'})['width'] == 440
        assert ok('/api/ui/island', {'position': 'top_center', 'enabled': True})['ok']
        assert ok('/api/volume', {'level': 65})['volume'] == 65
        assert ok('/api/brightness', {'level': 80})['brightness'] == 80
        assert ok('/api/state/low_power', {'enabled': True})['low_power'] is True
        ok('/api/state/low_power', {'enabled': False})
        print('PASS V6 Spatial Glass, physical resize, instant hardware controls & low power')

        # File integrity, isolation, persistence, revocation
        ok('/api/devices/target', {'device_id': a})
        payload = os.urandom(2 * 1024 * 1024)
        u = ok('/api/upload', payload, headers={'X-Filename': 'studio.bin', 'X-Direction': 'to_phone', 'X-Target-Device': a})
        tid = u['transfer_id']
        assert ok('/api/download/to_phone/studio.bin', token=ta) == payload
        assert req('/api/download/to_phone/studio.bin', token=tb)[0] == 403
        ok('/api/shutdown', {}); p.wait(10)
        start()
        assert len(ok('/api/transfers/pending', token=ta)['items']) == 1
        ok('/api/files/ack', {'transfer_id': tid}, ta)
        assert not ok('/api/transfers/pending', token=ta)['items']
        ok('/api/devices/revoke', {'device_id': a})
        assert req('/api/info', token=ta)[0] == 401
        ok('/api/shutdown', {}); p.wait(8)
        print('ALL GLASSBRIDGE V6 QA TESTS PASSED!')
    finally:
        if p and p.poll() is None:
            p.terminate(); p.wait()
