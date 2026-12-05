"""
Private hotspot for TabDraw (Windows 10/11).

Tries, in order:
  1. Wi-Fi Direct "legacy" access point: runs on a virtual adapter next to your
     normal Wi-Fi, so the PC keeps its internet. Works even with no internet.
  2. Windows Mobile Hotspot: needs an internet connection to share.

Both give the tablet a normal Wi-Fi network (name + password) to join.
"""
import asyncio
import sys
import time

IS_WIN = sys.platform == "win32"
MOBILE_HOTSPOT_IP = "192.168.137.1"


def _ipv4_set():
    import psutil
    out = set()
    for name, addrs in psutil.net_if_addrs().items():
        for a in addrs:
            if a.family.name == "AF_INET" and not a.address.startswith(("127.", "169.254.")):
                out.add((name, a.address))
    return out


class Hotspot:
    def __init__(self, ssid, password):
        self.ssid = ssid
        self.password = password
        self.kind = None          # "wifi-direct" | "mobile-hotspot" | None
        self.ip = None
        self.message = "off"
        self._pub = None
        self._listener = None
        self._devices = []
        self._mgr = None
        self._mobile_restore = None
        self._loop = None

    # ------------------------------------------------------------------ #
    async def start(self, mode="auto"):
        """mode: auto | wifidirect | mobile | off. Returns True if a hotspot is up."""
        if mode == "off":
            self.message = "hotspot disabled (--hotspot off)"
            return False
        if not IS_WIN:
            self.message = "hotspot needs Windows"
            return False
        self._loop = asyncio.get_running_loop()
        errors = []
        if mode in ("auto", "wifidirect"):
            try:
                await self._start_wifi_direct()
                return True
            except Exception as e:  # noqa: BLE001
                errors.append(f"Wi-Fi Direct: {e}")
                self._stop_wifi_direct()
        if mode in ("auto", "mobile"):
            try:
                await self._start_mobile_hotspot()
                return True
            except Exception as e:  # noqa: BLE001
                errors.append(f"Mobile Hotspot: {e}")
        self.message = "could not start hotspot. " + " | ".join(errors)
        return False

    async def stop(self):
        if self.kind == "wifi-direct":
            self._stop_wifi_direct()
        elif self.kind == "mobile-hotspot":
            await self._stop_mobile_hotspot()
        self.kind = None

    # ------------------------- Wi-Fi Direct ---------------------------- #
    async def _start_wifi_direct(self):
        from winrt.windows.devices.wifidirect import (
            WiFiDirectAdvertisementListenStateDiscoverability as Discover,
            WiFiDirectAdvertisementPublisher,
            WiFiDirectAdvertisementPublisherStatus as PubStatus,
            WiFiDirectConnectionListener,
        )
        from winrt.windows.security.credentials import PasswordCredential

        before = _ipv4_set()

        pub = WiFiDirectAdvertisementPublisher()
        adv = pub.advertisement
        adv.is_autonomous_group_owner_enabled = True
        adv.listen_state_discoverability = Discover.NORMAL
        cred = PasswordCredential()
        cred.password = self.password
        legacy = adv.legacy_settings
        legacy.is_enabled = True
        legacy.ssid = self.ssid
        legacy.passphrase = cred

        # Phones/tablets joining as normal Wi-Fi clients arrive as connection
        # requests; accept each one and keep a reference so it stays connected.
        listener = WiFiDirectConnectionListener()
        listener.add_connection_requested(self._on_connection_requested)

        self._pub, self._listener = pub, listener
        pub.start()

        deadline = time.monotonic() + 5
        while pub.status not in (PubStatus.STARTED, PubStatus.ABORTED) and time.monotonic() < deadline:
            await asyncio.sleep(0.1)
        if pub.status != PubStatus.STARTED:
            raise RuntimeError(f"publisher status {pub.status.name}. "
                               "Is Wi-Fi turned on, and does the Wi-Fi card support Wi-Fi Direct?")

        self.kind = "wifi-direct"
        self.ip = await self._wait_new_ip(before) or MOBILE_HOTSPOT_IP
        self.message = f"Wi-Fi Direct hotspot '{self.ssid}' is on (your PC keeps its internet)"

    def _on_connection_requested(self, _sender, args):
        try:
            req = args.get_connection_request()
            dev_id = req.device_information.id
        except Exception as e:  # noqa: BLE001
            print(f"[hotspot] bad connection request: {e}")
            return
        self._loop.call_soon_threadsafe(lambda: asyncio.ensure_future(self._accept(dev_id)))

    async def _accept(self, dev_id):
        from winrt.windows.devices.wifidirect import WiFiDirectDevice
        try:
            dev = await WiFiDirectDevice.from_id_async(dev_id)
            if dev is not None:
                self._devices.append(dev)
                print("[hotspot] tablet joined the Wi-Fi")
        except Exception as e:  # noqa: BLE001
            print(f"[hotspot] could not accept device: {e}")

    async def _wait_new_ip(self, before, timeout=8):
        """The Wi-Fi Direct adapter gets its own IP; find it by diffing adapters."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            new = _ipv4_set() - before
            for name, ip in sorted(new):
                if ip.startswith("192.168.137."):
                    return ip
            if new:
                return sorted(new)[0][1]
            await asyncio.sleep(0.5)
        return None

    def _stop_wifi_direct(self):
        for d in self._devices:
            try:
                d.close()
            except Exception:  # noqa: BLE001
                pass
        self._devices.clear()
        if self._pub is not None:
            try:
                self._pub.stop()
            except Exception:  # noqa: BLE001
                pass
        self._pub = self._listener = None

    # ------------------------ Mobile Hotspot --------------------------- #
    async def _start_mobile_hotspot(self):
        from winrt.windows.networking.connectivity import NetworkInformation
        from winrt.windows.networking.networkoperators import (
            NetworkOperatorTetheringAccessPointConfiguration as APConfig,
            NetworkOperatorTetheringManager as Manager,
            TetheringOperationalState,
            TetheringOperationStatus,
        )

        profile = NetworkInformation.get_internet_connection_profile()
        if profile is None:
            raise RuntimeError("no internet connection to share")
        mgr = Manager.create_from_connection_profile(profile)

        old = mgr.get_current_access_point_configuration()
        was_on = mgr.tethering_operational_state == TetheringOperationalState.ON
        self._mobile_restore = (old.ssid, old.passphrase, was_on)

        cfg = APConfig()
        cfg.ssid = self.ssid
        cfg.passphrase = self.password
        await mgr.configure_access_point_async(cfg)
        try:
            await Manager.disable_no_connections_timeout_async()  # don't auto-off after 5 min idle
        except Exception:  # noqa: BLE001
            pass
        if was_on:
            await mgr.stop_tethering_async()
        res = await mgr.start_tethering_async()
        if res.status != TetheringOperationStatus.SUCCESS:
            raise RuntimeError(f"{res.status.name} {res.additional_error_message or ''}".strip())

        self._mgr = mgr
        self.kind = "mobile-hotspot"
        self.ip = MOBILE_HOTSPOT_IP
        self.message = f"Windows Mobile Hotspot '{self.ssid}' is on"

    async def _stop_mobile_hotspot(self):
        from winrt.windows.networking.networkoperators import (
            NetworkOperatorTetheringAccessPointConfiguration as APConfig,
        )
        if self._mgr is None:
            return
        try:
            await self._mgr.stop_tethering_async()
            if self._mobile_restore and self._mobile_restore[0]:
                ssid, pw, was_on = self._mobile_restore
                cfg = APConfig()
                cfg.ssid, cfg.passphrase = ssid, pw
                await self._mgr.configure_access_point_async(cfg)  # put your old hotspot name back
                if was_on:
                    await self._mgr.start_tethering_async()
        except Exception as e:  # noqa: BLE001
            print(f"[hotspot] could not restore Mobile Hotspot settings: {e}")
        self._mgr = None
