#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
phonebot.py — Telegram -> ADB bridge, hosted on Render.
Controls an Android phone over wireless ADB + Tailscale from a Telegram chat.
"""

import os, re, subprocess, threading, time, datetime, urllib.parse, traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import telebot
from telebot.apihelper import ApiTelegramException

# ============ CONFIG — comes from Render environment variables ============
BOT_TOKEN = os.environ["BOT_TOKEN"]          # from @BotFather
CHAT_ID   = int(os.environ["CHAT_ID"])       # your numeric chat id
TARGET    = os.environ.get("TARGET", "")     # e.g. "100.64.1.23:45085"
HTTP_PORT = int(os.environ.get("PORT", "8080"))
UNLOCK_PIN = os.environ.get("UNLOCK_PIN", "") # optional PIN for /unlock
# ========================================================================

WORKDIR    = os.path.join(os.path.dirname(os.path.abspath(__file__)), "files")
UPLOAD_DIR = os.path.join(WORKDIR, "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

bot = telebot.TeleBot(BOT_TOKEN)

# ------------------------------------------------------------------ ADB --
def adb(*args, binary=False, timeout=None):
    cmd = ["adb"] + (["-s", TARGET] if TARGET else []) + [str(a) for a in args]
    p = subprocess.run(cmd, capture_output=True, timeout=timeout)
    if binary:
        return p.stdout, p.returncode
    out = (p.stdout + p.stderr).decode("utf-8", "replace")
    return out, p.returncode

def sh(cmdstr, timeout=None):
    return adb("shell", cmdstr, timeout=timeout)[0].strip()

# ------------------------------------------------------------ formatting --
def parse_rows(out, keys):
    rows = []
    for line in out.splitlines():
        if not line.strip().startswith("Row:"):
            continue
        row = {}
        for k in keys:
            m = re.search(r"\b" + k + r"=(.*?)(,\s\w+=|$)", line)
            row[k] = (m.group(1) if m else "").strip()
        if any(row.values()):
            rows.append(row)
    return rows

def fdate(ms):
    try:
        return datetime.datetime.fromtimestamp(int(ms) / 1000).strftime("%m-%d %H:%M")
    except Exception:
        return "?"

def reply(msg, text):
    """Reply with retries; switch to file if too long."""
    if not text.strip():
        text = "(empty)"
    for attempt in range(5):
        try:
            if len(text) <= 3900:
                bot.reply_to(msg, text)
            else:
                p = os.path.join(WORKDIR, "report_%s.txt" % time.strftime("%H%M%S"))
                with open(p, "w", encoding="utf-8") as f:
                    f.write(text)
                with open(p, "rb") as f:
                    bot.send_document(CHAT_ID, f, caption="Report (%d lines)" % text.count("\n"))
            return
        except Exception as e:
            if attempt == 4:
                try: bot.send_message(CHAT_ID, "Send failed after 5 tries: %s" % e)
                except Exception: pass
            time.sleep(3)

def try_grant(perm):
    sh("pm grant com.android.shell android.permission.%s" % perm)

# ---------------------------------------------------- capture web page ----
CAPTURE_PAGE = """<!doctype html><html><head>
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>PhoneBot</title><style>
body{font-family:sans-serif;background:#111;color:#eee;margin:0;height:100vh;
display:flex;flex-direction:column;align-items:center;justify-content:center}
button{margin:8px;padding:14px 30px;font-size:16px;border-radius:8px;border:0}
.v{max-width:100%;border-radius:8px}#st{margin-bottom:12px}
</style></head><body>
<div id="st">PhoneBot capture page</div>
<video id="v" autoplay playsinline muted class="v" style="display:none"></video>
<div id="b"><button onclick="photo('front')">Front photo</button>
<button onclick="photo('back')">Back photo</button>
<button onclick="mic()">Record mic</button></div>
<script>
const q=new URLSearchParams(location.search);
const secs=parseInt(q.get('secs')||'10');
function st(t){document.getElementById('st').textContent=t}
async function photo(facing){
  const vid=document.getElementById('v');
  try{
    st('Requesting camera…');
    const s=await navigator.mediaDevices.getUserMedia(
      {video:{facingMode:facing==='front'?'user':'environment'}});
    vid.style.display='block';
    vid.srcObject=s; await vid.play();
    await new Promise(r=>setTimeout(r,600));
    const c=document.createElement('canvas');
    c.width=vid.videoWidth; c.height=vid.videoHeight;
    c.getContext('2d').drawImage(vid,0,0);
    s.getTracks().forEach(t=>t.stop()); vid.style.display='none';
    c.toBlob(b=>upload(b,'photo_'+facing+'_'+Date.now()+'.jpg'),'image/jpeg',0.92);
  }catch(e){st('Camera error: '+e.message)}
}
async function mic(){
  try{
    st('Requesting microphone…');
    const s=await navigator.mediaDevices.getUserMedia({audio:true});
    let mr; const chunks=[];
    const m=MediaRecorder.isTypeSupported('audio/webm;codecs=opus');
    mr=m?new MediaRecorder(s,{mimeType:'audio/webm;codecs=opus'}):new MediaRecorder(s);
    mr.ondataavailable=e=>chunks.push(e.data);
    mr.onstop=()=>{s.getTracks().forEach(t=>t.stop());
      upload(new Blob(chunks,{type:mr.mimeType}),'mic_'+Date.now()+'.webm')};
    mr.start(); st('Recording '+secs+'s… 0');
    let left=secs;
    const iv=setInterval(()=>{left--;st('Recording… '+left+'s');
      if(left<=1)clearInterval(iv)},1000);
    setTimeout(()=>{try{mr.stop()}catch(e){}},secs*1000);
  }catch(e){st('Mic error: '+e.message)}
}
async function upload(blob,name){
  st('Uploading…');
  try{
    const r=await fetch('/upload?name='+encodeURIComponent(name),
      {method:'POST',body:blob});
    st(r.ok?'Sent to Telegram OK':'Upload failed');
  }catch(e){st('Upload failed: '+e.message)}
}
if(q.get('auto')){
  if(q.get('mode')==='mic') mic();
  else photo(q.get('mode')||'front');
}
</script></body></html>"""

def deliver(name, local):
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        with open(local, "rb") as f:
            if name.startswith("photo_"):
                bot.send_photo(CHAT_ID, f, caption=ts)
            elif name.startswith("mic_"):
                bot.send_document(CHAT_ID, f, caption="Microphone %s" % ts)
            else:
                bot.send_document(CHAT_ID, f, caption="%s (%s)" % (name, ts))
    except Exception as e:
        try:
            bot.send_message(CHAT_ID, "Upload received (%s) but forwarding failed: %s" % (name, e))
        except Exception:
            pass

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path in ("/", "/capture", "/capture.html"):
            body = CAPTURE_PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404)

    def do_POST(self):
        try:
            parsed = urllib.parse.urlparse(self.path)
            if not parsed.path.startswith("/upload"):
                return self.send_error(404)
            name = os.path.basename(
                urllib.parse.parse_qs(parsed.query).get("name", ["file.bin"])[0]
            ) or "file.bin"
            length = int(self.headers.get("Content-Length", "0"))
            data = self.rfile.read(length)
            local = os.path.join(UPLOAD_DIR, name)
            with open(local, "wb") as f:
                f.write(data)
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
            threading.Thread(target=deliver, args=(name, local), daemon=True).start()
        except Exception:
            try: self.send_error(500)
            except Exception: pass

    def log_message(self, *a):
        pass

SERVER = None
def start_server():
    global SERVER
    SERVER = ThreadingHTTPServer(("0.0.0.0", HTTP_PORT), Handler)
    threading.Thread(target=SERVER.serve_forever, daemon=True).start()

def ensure_reverse():
    adb("reverse", "tcp:%d" % HTTP_PORT, "tcp:%d" % HTTP_PORT)

# ------------------------------------------------------------ commands ----
HELP = """\
*PhoneBot commands*

Battery:
/battery - real battery level
/spoof N - show N% in status bar (e.g. /spoof 15)
/resetbt - un-spoof battery

Screen & sound:
/bright N - brightness 0-255
/vol N - media volume 0-15
/dnd on|off - Do Not Disturb
/screenshot - capture screen
/screenrec [s] - record screen (max 180s, no audio)

Capture (via phone browser):
/photo front|back - take camera photo
/mic [secs] - record microphone

Data:
/location - last GPS fix + maps link
/sms [n] - latest SMS (default 10)
/calls [n] - call log (default 10)
/contacts - contact list
/apps - installed apps
/download /path/file - pull any file

Control:
/lock , /unlock - screen lock
/ring - set urgent alarm (phone rings ~1 min)
/reboot - reboot phone
/open URL-or-package - open website/app
/shell CMD - raw adb shell command
/status - device connection status
/diag - diagnose connection from Render side
/help - this list"""

def route(msg, text):
    parts = text.split(maxsplit=1)
    cmd = parts[0].split("@")[0].lower()
    arg  = parts[1].strip() if len(parts) > 1 else ""

    if cmd == "/battery":
        out = sh("dumpsys battery")
        lvl  = re.search(r"level:\s*(\d+)", out)
        pwrd = re.search(r"AC powered:\s*(\w+)", out)
        temp = re.search(r"temperature:\s*(\d+)", out)
        reply(msg, "Battery: %s%%\nAC power: %s\nTemp: %.1f C" % (
            lvl.group(1) if lvl else "?",
            pwrd.group(1) if pwrd else "?",
            (int(temp.group(1)) / 10) if temp else 0))

    elif cmd == "/diag":
        def run(c, timeout=25):
            try:
                p = subprocess.run(c, shell=True, capture_output=True, timeout=timeout)
                out = (p.stdout + p.stderr).decode("utf-8", "replace").strip()
            except Exception as e:
                out = "ERROR: %s" % e
            return out or "(no output)"

        text = (
            "== tailscale status ==\n" + run("tailscale status") +
            "\n\n== adb connect %s ==\n" % TARGET
            + run("adb connect %s" % TARGET) +
            "\n\n== adb devices ==\n" + run("adb devices") +
            "\n\n== proxy test (tailscale SOCKS) ==\n"
            + run("proxychains4 -q -f /app/proxychains.conf "
                  "curl -s --max-time 10 https://ipinfo.io/ip")
        )
        reply(msg, text)

   elif cmd == "/pair":
        # usage: /pair <pair-port> <6-digit-code>
        # Keep the phone's "Pair device with this phone" dialog OPEN while sending!
        pp = arg.split()
        if len(pp) != 2:
            reply(msg, "Usage: /pair <pair-port> <6-digit-code>"); return
        p = subprocess.run(
            ["proxychains4", "-q", "-f", "/app/proxychains.conf",
             "adb", "pair", "%s:%s" % (TARGET.split(":")[0], pp[0]), pp[1]],
            capture_output=True, timeout=30)
        out = (p.stdout + p.stderr).decode("utf-8", "replace")
        if "Successfully" in out:
            c = subprocess.run(["adb", "connect", TARGET], capture_output=True)
            out += "\n" + (c.stdout + c.stderr).decode()
        reply(msg, out[-1500:])
    
    elif cmd in ("/spoof", "/spoofbt"):
        n = max(0, min(100, int(arg or "50")))
        sh("dumpsys battery set level %d" % n)
        reply(msg, "Status bar will now show %d%%. Use /resetbt to undo." % n)

    elif cmd in ("/resetbt", "/resetbattery"):
        sh("dumpsys battery reset")
        reply(msg, "Battery indicator reset to real value.")

    elif cmd == "/bright":
        n = max(0, min(255, int(arg or "128")))
        sh("settings put system screen_brightness %d" % n)
        reply(msg, "Brightness set to %d." % n)

    elif cmd == "/vol":
        n = max(0, min(15, int(arg or "8")))
        out = sh("media volume --show --stream 3 --set %d" % n)
        reply(msg, "Media volume: %s" % (out.splitlines()[-1] if out else "set."))

    elif cmd == "/dnd":
        mode = arg.lower() if arg else "on"
        sh("cmd notification set_dnd %s" % ("priority" if mode == "on" else "all"))
        reply(msg, "Do Not Disturb %s." % mode)

    elif cmd == "/screenshot":
        data, rc = adb("exec-out", "screencap", "-p", binary=True, timeout=30)
        if rc != 0 or not data:
            reply(msg, "Screenshot failed (is the device connected?)."); return
        p = os.path.join(WORKDIR, "screen_%s.png" % time.strftime("%H%M%S"))
        with open(p, "wb") as f:
            f.write(data)
        with open(p, "rb") as f:
            bot.send_photo(CHAT_ID, f, caption=time.strftime("%Y-%m-%d %H:%M:%S"))

    elif cmd == "/screenrec":
        secs = max(1, min(180, int(arg) if arg else 30))
        bot.reply_to(msg, "Recording screen for %ds…" % secs)
        sh("rm -f /sdcard/phonebot_rec.mp4")
        _, rc = adb("shell", "screenrecord", "--time-limit", str(secs),
                    "--bit-rate", "6000000", "/sdcard/phonebot_rec.mp4",
                    timeout=secs + 60)
        local = os.path.join(WORKDIR, "screenrec.mp4")
        if not adb_pull("/sdcard/phonebot_rec.mp4", local)[0]:
            reply(msg, "Recording failed (rc=%d)." % rc); return
        sh("rm -f /sdcard/phonebot_rec.mp4")
        with open(local, "rb") as f:
            bot.send_video(CHAT_ID, f, caption="Screen %ds" % secs,
                           supports_streaming=True)

    elif cmd in ("/photo", "/camera"):
        mode = (arg or "back").lower()
        if mode not in ("front", "back"):
            reply(msg, "Usage: /photo front|back"); return
        ensure_reverse()
        sh('am start -a android.intent.action.VIEW -d '
           '"http://localhost:%d/?mode=%s&auto=1"' % (HTTP_PORT, mode))
        reply(msg, "Capture page opening on the phone… "
                   "(first time only: tap Allow on the camera permission)")

    elif cmd == "/mic":
        secs = max(1, min(300, int(arg) if arg else 10))
        ensure_reverse()
        sh('am start -a android.intent.action.VIEW -d '
           '"http://localhost:%d/?mode=mic&secs=%d&auto=1"' % (HTTP_PORT, secs))
        reply(msg, "Mic recording %ds starting on the phone… "
                   "(first time only: tap Allow on the mic permission)" % secs)

    elif cmd == "/location":
        out = sh("dumpsys location")
        m = re.search(r"last location=.*?Location\[\w+\s*(-?\d+\.\d+)[,\s]+(-?\d+\.\d+)",
                      out, re.S)
        if not m:
            m = re.search(r"Location\[\w+\s*(-?\d+\.\d+)[,\s]+(-?\d+\.\d+)", out)
        if m:
            lat, lng = m.group(1), m.group(2)
            reply(msg, "GPS fix:\nlat %s  lng %s\nhttps://maps.google.com/?q=%s,%s"
                  % (lat, lng, lat, lng))
        else:
            reply(msg, "No GPS fix yet. Open Google Maps on the phone for a minute "
                       "to get a satellite lock, then retry.")

    elif cmd == "/sms":
        n = max(1, min(200, int(arg) if arg else 10))
        out = sh('content query --uri content://sms '
                 '--projection address:body:date --sort "date DESC"')
        rows = parse_rows(out, ["date", "address", "body"])
        if not rows:
            reply(msg, "No SMS readable. Check the permission grants."); return
        lines = ["%s  %s: %s" % (fdate(r["date"]), r["address"], r["body"])
                 for r in rows[:n]] or ["(no messages)"]
        reply(msg, "Last %d SMS:\n%s" % (min(n, len(rows)), "\n".join(lines)))

    elif cmd == "/calls":
        n = max(1, min(200, int(arg) if arg else 10))
        out = sh('content query --uri content://call_log/calls '
                 '--projection name:number:type:date --sort "date DESC"')
        TYPES = {"1": "in", "2": "out", "3": "missed"}
        rows = parse_rows(out, ["date", "name", "number", "type"])
        if not rows:
            reply(msg, "No call log readable. Check the permission grants."); return
        lines = ["%s  [%s] %s %s" % (fdate(r["date"]),
                                      TYPES.get(r["type"], r["type"]),
                                      r["name"] or "", r["number"])
                 for r in rows[:n]] or ["(no calls)"]
        reply(msg, "Last %d calls:\n%s" % (min(n, len(rows)), "\n".join(lines)))

    elif cmd == "/contacts":
        out = sh("content query --uri content://com.android.contacts/data "
                 '--projection display_name:data1 '
                 "--where \"mimetype='vnd.android.cursor.item/phone_v2'\"")
        rows = parse_rows(out, ["display_name", "data1"])
        if not rows:
            reply(msg, "No contacts readable. Check the permission grants."); return
        lines = ["%s: %s" % (r["display_name"], r["data1"]) for r in rows]
        reply(msg, "%d contacts:\n%s" % (len(lines), "\n".join(lines)))

    elif cmd == "/apps":
        out = sh("pm list packages -3")
        pkgs = sorted(l.replace("package:", "") for l in out.splitlines()
                      if l.startswith("package:"))
        reply(msg, "%d user apps:\n%s" % (len(pkgs), "\n".join(pkgs) or "(none)"))

    elif cmd in ("/download", "/file"):
        arg = arg.replace("file://", "").strip()
        if not arg:
            reply(msg, "Usage: /download /sdcard/DCIM/Camera/photo.jpg"); return
        local = os.path.join(WORKDIR, os.path.basename(arg))
        ok, out = adb_pull(arg, local)
        if not ok:
            reply(msg, "Pull failed:\n%s" % out.strip()[:500]); return
        with open(local, "rb") as f:
            try:
                bot.send_document(CHAT_ID, f, caption=os.path.basename(arg))
            except ApiTelegramException as e:
                reply(msg, "File pulled but too big for Telegram (>50MB?): %s" % e)

    elif cmd == "/lock":
        if "mWakefulness=Awake" in sh("dumpsys power"):
            sh("input keyevent 26")
            reply(msg, "Screen locked.")
        else:
            reply(msg, "Screen was already off.")

    elif cmd == "/unlock":
        sh("input keyevent KEYCODE_WAKEUP")
        time.sleep(0.8)
        if UNLOCK_PIN:
            sh("input keyevent 82"); time.sleep(0.6)
            sh("input text %s" % UNLOCK_PIN); time.sleep(0.4)
            sh("input keyevent 66")
        else:
            sh("wm dismiss-keyguard")
        reply(msg, "Unlock performed." + ("" if UNLOCK_PIN else
               " (No PIN set — swipe-only locks work; for a PIN set UNLOCK_PIN env var.)"))

    elif cmd == "/reboot":
        bot.reply_to(msg, "Rebooting. If the wireless debugging port changed, "
                         "update TARGET in the Render dashboard.")
        adb("reboot")

    elif cmd == "/ring":
        t = datetime.datetime.now() + datetime.timedelta(minutes=2)
        out = sh('am start -a android.intent.action.SET_ALARM '
                 '--ei android.intent.extra.alarm.HOUR %d '
                 '--ei android.intent.extra.alarm.MINUTES %d '
                 '--es android.intent.extra.alarm.MESSAGE "PhoneBot" '
                 '--ez android.intent.extra.alarm.SKIP_UI true '
                 '--ez android.intent.extra.alarm.VIBRATE true'
                 % (t.hour, t.minute))
        ok = "Error" not in out and "Warning" not in out
        reply(msg, ("Urgent alarm set for %02d:%02d — the phone will ring in about "
                    "a minute." % (t.hour, t.minute)) if ok else
                   "Could not set alarm: %s" % out[:300])

    elif cmd == "/open":
        if not arg:
            reply(msg, "Usage: /open https://example.com  or  /open com.twitter.android")
        elif arg.startswith("http://") or arg.startswith("https://"):
            sh('am start -a android.intent.action.VIEW -d "%s"' % arg)
            reply(msg, "Opened %s" % arg)
        else:
            out = sh("monkey -p %s -c android.intent.category.LAUNCHER 1" % arg)
            reply(msg, "Launched %s" % arg if "No activities found" not in out
                  else "App not found: %s" % arg)

    elif cmd == "/shell":
        if not arg:
            reply(msg, "Usage: /shell dumpsys battery")
        else:
            reply(msg, "$ %s\n%s" % (arg, sh(arg, timeout=60)))

    elif cmd == "/status":
        out, _ = adb("devices")
        lvl = re.search(r"level:\s*(\d+)",
                        sh("dumpsys battery"))
        ok = TARGET in out if TARGET else "device" in out
        reply(msg, "adb devices:\n%s\nTarget: %s\nConnection: %s\nPhone battery: %s%%"
              % (out.strip(), TARGET or "(first connected)", "OK" if ok else "OFFLINE",
                 lvl.group(1) if lvl else "?"))

    elif cmd in ("/help", "/start"):
        reply(msg, HELP)

    else:
        reply(msg, "Unknown command. /help for the list.")

def adb_pull(remote, local):
    return adb("pull", remote, local)

@bot.message_handler(func=lambda m: True)
def on_msg(m):
    if m.chat.id != CHAT_ID:
        try: bot.reply_to(m, "Not authorized.")
        except Exception: pass
        return
    text = (m.text or "").strip()
    if not text.startswith("/"):
        reply(m, "Commands start with / - see /help")
        return
    try:
        route(m, text)
    except ValueError:
        reply(m, "That command needs a number (e.g. /spoof 15).")
    except Exception as e:
        reply(m, "Error: %s" % e)
        traceback.print_exc()

# ------------------------------------------------------------------ main --
if __name__ == "__main__":
    start_server()
    for p in ("READ_SMS", "READ_CONTACTS", "READ_CALL_LOG"):
        try_grant(p)
    print("PhoneBot starting: HTTP on port %d" % HTTP_PORT, flush=True)
    try:
        bot.send_message(CHAT_ID, "PhoneBot online. /help for commands.")
    except Exception:
        pass
    bot.infinity_polling(skip_pending=True)
