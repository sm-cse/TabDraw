"""Saved pairing settings, firewall rule and the PC-side QR setup page."""
import ctypes
import html
import json
import secrets
import string
import subprocess
import sys
from pathlib import Path

import segno
from segno import helpers

CONFIG = Path(__file__).resolve().parent / "tabdraw_config.json"
IS_WIN = sys.platform == "win32"


def _rand(n, alphabet=string.ascii_letters + string.digits):
    return "".join(secrets.choice(alphabet) for _ in range(n))


def load_config(reset=False):
    """SSID, Wi-Fi password and link token stay the same between runs,
    so the tablet remembers the Wi-Fi and the bookmarked link keeps working."""
    if CONFIG.exists() and not reset:
        try:
            cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
            if all(k in cfg for k in ("ssid", "password", "token")):
                return cfg
        except Exception:  # noqa: BLE001
            pass
    cfg = {
        "ssid": "TabDraw-" + _rand(4, string.ascii_uppercase + string.digits),
        "password": _rand(12),
        "token": _rand(10),
    }
    CONFIG.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return cfg


def is_admin():
    if not IS_WIN:
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def ensure_firewall(port):
    """The hotspot network is usually classed as 'Public', where Windows blocks
    incoming connections. Add one inbound rule for TabDraw's port."""
    if not IS_WIN:
        return "n/a"
    if not is_admin():
        return ("not admin: if the tablet can't open the link, run start.bat as administrator once "
                "so TabDraw can add a firewall rule")
    name = f"TabDraw (TCP {port})"
    flags = 0x08000000  # CREATE_NO_WINDOW
    subprocess.run(["netsh", "advfirewall", "firewall", "delete", "rule", f"name={name}"],
                   capture_output=True, creationflags=flags)
    r = subprocess.run(["netsh", "advfirewall", "firewall", "add", "rule", f"name={name}", "dir=in",
                        "action=allow", "protocol=TCP", f"localport={port}", "profile=any"],
                       capture_output=True, text=True, creationflags=flags)
    return "firewall rule ok" if r.returncode == 0 else f"firewall rule failed: {r.stdout.strip()}"


def _qr_svg(data):
    return segno.make(data, error="m").svg_inline(scale=7, border=2, dark="#111", light="#fff", omitsize=True)


def wifi_qr(ssid, password):
    return segno.make(helpers.make_wifi_data(ssid=ssid, password=password, security="WPA"),
                      error="m").svg_inline(scale=7, border=2, dark="#111", light="#fff", omitsize=True)


def render_setup(state):
    e = html.escape
    cfg = state["cfg"]
    hs = state["hotspot"]
    url = state["url"]
    hotspot_on = hs.kind is not None

    if hotspot_on:
        step1 = f"""
        <div class="card">
          <h2><span>1</span> Join the Wi-Fi</h2>
          <div class="secret">
            <div class="qr">{wifi_qr(cfg['ssid'], cfg['password'])}</div>
            <p class="small">Network <b>{e(cfg['ssid'])}</b> · password <code>{e(cfg['password'])}</code></p>
          </div>
          <div class="cover">Hidden</div>
          <p>Scan with the tablet's <b>Camera</b> and tap <b>Join</b>.</p>
        </div>"""
    else:
        step1 = f"""
        <div class="card warn">
          <h2><span>1</span> Same Wi-Fi</h2>
          <p>Hotspot is off: {e(hs.message)}</p>
          <p>Connect the tablet to the <b>same Wi-Fi as this PC</b> instead.</p>
        </div>"""

    return f"""<!doctype html><html><head><meta charset="utf-8"><title>TabDraw – pair tablet</title>
<style>
 body{{margin:0;font:15px system-ui,sans-serif;background:#f4f4f2;color:#222}}
 header{{padding:22px 32px 6px}} h1{{margin:0;font-size:22px}}
 #st{{margin:6px 0 0;color:#666}} #st.ok{{color:#1d7a46;font-weight:600}}
 .row{{display:flex;gap:24px;padding:18px 32px;flex-wrap:wrap}}
 .card{{background:#fff;border-radius:16px;padding:20px 24px;box-shadow:0 1px 3px #0001;width:330px}}
 .card.warn{{background:#fff7e6}}
 h2{{font-size:17px;margin:0 0 12px;display:flex;align-items:center;gap:10px}}
 h2 span{{background:#222;color:#fff;border-radius:50%;width:26px;height:26px;display:inline-grid;place-items:center;font-size:14px}}
 .qr svg{{width:260px;height:260px;display:block;margin:auto}}
 .small{{font-size:13px;color:#555;word-break:break-all}} code{{background:#eee;padding:1px 5px;border-radius:4px;white-space:nowrap}}
 ul{{padding-left:18px;color:#444}}
 .secret{{display:none}} body.shown .secret{{display:block}} body.shown .cover{{display:none}}
 .cover{{height:260px;display:grid;place-items:center;background:#eee;border-radius:12px;color:#888;font-weight:600}}
 #reveal{{margin-top:10px;font:600 15px system-ui;padding:10px 18px;border:0;border-radius:10px;background:#222;color:#fff;cursor:pointer}}
</style></head><body>
<header><h1>Pair your tablet with TabDraw</h1><p id="st">Waiting for the tablet…</p>
<button id="reveal">Show QR codes</button></header>
<div class="row">
 {step1}
 <div class="card">
   <h2><span>2</span> Open the drawing page</h2>
   <div class="secret">
     <div class="qr">{_qr_svg(url)}</div>
     <p class="small">{e(url)}</p>
   </div>
   <div class="cover">Hidden</div>
   <p>Scan again and open the link in <b>Chrome</b>.</p>
 </div>
 <div class="card">
   <h2><span>3</span> Next time</h2>
   <ul>
     <li>In Chrome tap <b>⋮ → Add to Home screen</b> to get a TabDraw icon.</li>
     <li>The tablet remembers the Wi-Fi, so after starting TabDraw on the PC just tap the icon.</li>
     <li>Tap <b>Full</b> on the tablet for fullscreen.</li>
   </ul>
   <p class="small">{e(hs.message)}<br>{e(state['firewall'])}</p>
 </div>
</div>
<script>
 const v = {state['version']};
 const btn = document.getElementById('reveal');
 let hideTimer;
 function setShown(on) {{
   document.body.classList.toggle('shown', on);
   btn.textContent = on ? 'Hide QR codes' : 'Show QR codes';
   clearTimeout(hideTimer);
   if (on) hideTimer = setTimeout(() => setShown(false), 60000);  // hide again after 1 minute
 }}
 btn.onclick = () => setShown(!document.body.classList.contains('shown'));
 let wasConnected = false;
 async function poll() {{
   try {{
     const r = await fetch('/setup.json'); const s = await r.json();
     if (s.version !== v) return location.reload();
     const st = document.getElementById('st');
     st.textContent = s.connected ? '✓ Tablet connected. You can close this page.' : 'Waiting for the tablet…';
     st.className = s.connected ? 'ok' : '';
     if (s.connected && !wasConnected) setShown(false);   // hide as soon as the tablet is in
     wasConnected = s.connected;
   }} catch (e) {{}}
   setTimeout(poll, 1500);
 }}
 poll();
</script></body></html>"""
