# TabDraw

Use a Galaxy Tab (S10 Lite + S Pen) as a drawing display for a Windows 11 PC.
The tablet shows your PC screen, and S Pen strokes reach Windows as real pen input,
with pressure, tilt, hover and the side button.

## Setup (once)

1. Install **Python 3.10+** from python.org (tick "Add python.exe to PATH").
2. Put this folder anywhere on the PC.

## Use

1. Double-click **start.bat** and click **Yes** on the administrator prompt.
   The window shows "TabDraw is starting..." straight away. The first run installs packages
   (about a minute); later runs skip that and start in a few seconds.
   Admin rights let TabDraw add a firewall rule, so the tablet can reach the PC over the hotspot.
2. TabDraw starts a **private hotspot** and opens a pairing page on the PC.
   Click **Show QR codes** there. They hide again after a minute, or as soon as the tablet connects,
   and the console window never prints the password or link.
3. On the tablet:
   - **QR 1:** scan it with the Camera app and tap **Join** to connect to the Wi-Fi.
   - **QR 2:** scan it and open the link in **Chrome**.
4. Tap **Full** on the tablet and draw. The pairing page shows "Tablet connected" once the tablet is linked.

**Next time:** in Chrome, tap ⋮ → **Add to Home screen**. The Wi-Fi name, password and link
stay the same (they're saved in `tabdraw_config.json`). So you just run start.bat and tap the icon;
the tablet rejoins the Wi-Fi by itself.

### The hotspot

- TabDraw first tries a **Wi-Fi Direct** hotspot. It runs next to your normal Wi-Fi, so the PC
  keeps its internet, and it works with no internet at all. Your Wi-Fi bandwidth is shared
  while you draw.
- If your Wi-Fi card can't do that, TabDraw uses **Windows Mobile Hotspot** instead. That needs
  the PC to be online. TabDraw puts your own hotspot name and password back when it stops.
- To check your card, run `netsh wlan show drivers` and look for
  "Wireless Display Supported: … Wi-Fi Driver: Yes".
- Use `--hotspot off` to skip the hotspot and use your normal Wi-Fi instead.
- Use `--new-pairing` to get a new Wi-Fi name, password and link, for example if someone else saw the QR codes.
- Closing TabDraw (Ctrl+C or closing the window) turns the hotspot off.

### USB mode (lower lag)

Turn on USB debugging on the tablet and install Android platform-tools on the PC. Then run:

```
adb reverse tcp:8765 tcp:8765
```

Open `http://localhost:8765/?token=...` on the tablet. The token is in `tabdraw_config.json`.

## Options

```
python server.py --list-monitors       show monitors
python server.py --monitor 2           mirror a different monitor
python server.py --quality 60          smaller patches over slow Wi-Fi
python server.py --no-dxcam            use the simpler capture if the fast one misbehaves
python server.py --max-width 1600      less bandwidth
python server.py --hotspot wifidirect  only Wi-Fi Direct (or: mobile, off)
python server.py --new-pairing         new Wi-Fi password and link token
python server.py --no-browser          don't open the pairing page
```

## Screen Ink

**Screen Ink off** (default): the S Pen is a real Windows pen inside apps that support pens:
Paint, PowerPoint (also in slide show once you pick the pen), OneNote, Krita, Photoshop and others.
- **Erase** (or holding the S Pen side button) works as the pen's eraser end. Apps that support it erase what you touch.
- **Undo** sends Ctrl+Z.

**Screen Ink on**: draws on a transparent layer over the whole screen, so it works over **anything**,
including Acrobat full screen with Beamer PDFs, browsers and videos. The app underneath is untouched.
Your keyboard and clicks still reach it, so slide keys keep working.
- **Pen** has 6 colours and 3 sizes (S/M/L), with pressure. **Erase** removes whole strokes you touch (the side button does this too).
- **Undo** removes the last stroke, and **Clear** removes them all.
- **◀ ▶** send Page Up / Page Down to change the slide, and clear the writing like PowerPoint does.
- **Present** opens a small menu: **PDF full screen** (Ctrl+L, Acrobat) or **PPT slide show** (F5, PowerPoint).
  Click the PDF or PowerPoint window on the PC first so the key reaches it.
- **Esc** sends the Esc key, to leave Acrobat full screen or a PowerPoint slide show (works with Screen Ink on or off).
- Turning Screen Ink off clears the writing.

The colour and size buttons are always visible. Tapping one while Screen Ink is off turns it on,
because they only affect Screen Ink.

**Beamer tip:** open the PDF in Acrobat, press Ctrl+L for full screen, turn **Screen Ink** on, and use
◀ ▶ (or a 3-finger swipe in Cursor mode) to change slides. With Screen Ink off, tapping in Acrobat full
screen just clicks, which moves to the next page.

**Pointer** (both modes, on by default): while the S Pen hovers, a dot shows where it is on the
PC screen, so people watching your slides can follow it. It turns into a ring when you're erasing,
and it disappears while the pen touches the screen. Tap ◎ Pointer to turn it off.
If Windows already shows its own pen cursor in Apps mode, you may see two pointers; turn one off.

The toolbar remembers your mode, colour, size and pointer setting on the tablet. ☰ hides it.

## Using your fingers: Touch or Cursor

Fingers do nothing unless you turn on one of these two buttons. Only one can be on at a time:
turning one on switches the other off. Both start off each time the page opens, so a resting hand
can't click anything by accident. The S Pen keeps working in every case.

**☝ Touch** makes the tab a touchscreen for the PC: what you touch is what gets tapped.
Drag, two-finger scroll and pinch-zoom work too, as real Windows touch input.

**🖱 (Cursor)** makes the tab a laptop touchpad. The PC's mouse arrow appears on the tab so you can see it.

| Gesture | Does |
|---|---|
| 1 finger slide | move the pointer (faster swipes go further) |
| tap | left click (it waits ~⅓ s in case a second tap follows) |
| double-tap | double-click |
| double-tap and hold, then slide | drag: select text, move windows, drag files (the button goes down as soon as you touch the second time) |
| 2-finger tap | right click |
| 2-finger slide | scroll, up/down and sideways |
| 2-finger pinch | zoom (Ctrl + wheel) |
| 3-finger tap | middle click |
| 3-finger swipe ← / → | next / previous slide (Page Down / Page Up) |
| 3-finger swipe ↑ / ↓ | Task view / show desktop |

With either mode on, fingers are ignored while the S Pen is near the screen, and any finger
already down is dropped when the pen arrives.

## Pen test

Tap the status line at the top-left of the tablet to see what the S Pen reports: pointer type,
live pressure, tilt, hover, the side button and the event rate. If "pressure varies" turns ✓ when you
press harder and lighter, pressure is reaching TabDraw.

Pressure works in Screen Ink and in Windows Ink apps that use it, such as OneNote, Whiteboard,
Krita, Photoshop, Clip Studio and Office's Draw tab. Some pens ignore pressure even with a real
pen tablet: for example, PowerPoint's slide-show pen draws at one fixed width.

If Windows rejects some events, the black window prints exactly which ones, for example
`[pen] Windows rejected pen hover [...] (error 87)`. TabDraw adapts automatically where it can.

## Tips

- Unless Touch or Cursor is on, fingers and palm are ignored, so only the S Pen draws.
- If the S Pen side button opens Air command, turn Air command off in the tablet's S Pen settings
  so the button can act as the eraser.
- **Krita:** Settings → Configure Krita → Tablet settings → choose **Windows Ink**.
- If the app you draw in runs as administrator, TabDraw needs to as well. start.bat already asks for this.

## How it works

- `server.py` captures the monitor (dxcam if `requirements-fast.txt` installed, otherwise mss),
  finds the rectangle that changed, and sends only that area as a small JPEG patch
  (libjpeg-turbo through simplejpeg if available). Up to 2 patches are in flight at once,
  and a new one is sent only after the tablet confirms an earlier one, so they never pile up.
- `client.html` draws the frames and sends pen events from Chrome's Pointer Events API,
  including coalesced points for smooth lines.
- With Screen Ink off the server replays those events through Windows' `InjectSyntheticPointerInput`
  as a synthetic **pen** device. With Screen Ink on, `overlay.py` draws them on a transparent,
  click-through, always-on-top window. That window shows up in the stream too.

## Security

Anyone who has the link with its token, and is on the same network, can use the pen on your PC.
The hotspot has a WPA2 password, and the pairing page only opens on the PC itself.
`tabdraw_config.json` holds the password and token, so don't share it.

## Ideas for later

- Hardware H.264 encoding (WebCodecs on the tablet) for 60 fps at higher resolutions
- A virtual display driver, to extend the desktop instead of mirroring it
- Mirroring just one window or one region of the screen
- A wrapper APK for a home-screen icon and keeping the screen awake
