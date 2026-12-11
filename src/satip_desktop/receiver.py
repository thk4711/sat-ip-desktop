"""Owned-backend SAT-IP setup/scanning. No appliance leases or root helpers."""
import json
from pathlib import Path
import time
import re

from satip_desktop.core.astra import transponders
from satip_desktop.core.backend import candidate as service_candidate

from .local_backend import private_json, source_url
from .discovery import search_servers
from .languages import normalize_language


def candidate(service, streams):
    channel = service_candidate(service, streams, languages=None)
    if channel:
        for track in channel["audio_tracks"]:
            track["language"] = normalize_language(track["language"])
        channel["languages"] = sorted({track["language"] for track in channel["audio_tracks"]})
    return channel


def flatten(node):
    return {"uuid": node["uuid"], **{p["id"]: p.get("value") for p in node.get("params", [])}}


class Receiver:
    def __init__(self, backend, tables):
        self.backend, self.tables = backend, Path(tables)
        self.journal = backend.directory / "scan-rollback.json"
        self.devices = {}

    def selection(self):
        path = self.backend.directory / "source.json"
        value = json.loads(path.read_text()) if path.exists() else {}
        if not isinstance(value, dict):
            raise ValueError("Cannot read your saved tuner. Please check your TV settings.")
        source_url(value.get("url", ""))
        if type(value.get("position", 1)) is not int or not 1 <= value.get("position", 1) <= 4:
            raise ValueError("Cannot read your saved satellite input.")
        # Older profiles saved the selection only in Tvheadend's database.
        if not value.get("frontend"):
            configured = []
            for path in (self.backend.directory / "tvheadend/input/satip/adapters").glob("*"):
                adapter = json.loads(path.read_text())
                for name, frontend in adapter.get("frontends", {}).items():
                    if frontend.get("enabled") and frontend.get("type") == "DVB-S":
                        for sat in frontend.get("satconf", []):
                            if sat.get("enabled") and sat.get("networks"):
                                configured.append({"frontend": frontend["uuid"], "name": name,
                                                   "position": sat["position"],
                                                   "device_uuid": adapter.get("device_uuid", "")})
            if len(configured) == 1:
                value = {**value, **configured[0]}
        return value

    def remember(self, frontend, name, position):
        device = self.devices.get(frontend, {})
        previous = self.selection()
        value = {"url": device.get("url") or self.backend.source or previous.get("url", ""),
                 "frontend": frontend, "name": name, "position": position,
                 "device_uuid": device.get("device_uuid", previous.get("device_uuid", ""))}
        private_json(self.backend.directory / "source.json", value)

    def saved_services(self):
        path = self.backend.directory / "channels.json"
        if not path.exists():
            return []
        value = json.loads(path.read_text())
        if "services" in value:
            return list(dict.fromkeys(value["services"]))
        services = []
        for uuid, _name in value.get("channels", []):
            if not re.fullmatch(r"[0-9a-f]{32}", uuid):
                continue
            path = self.backend.directory / "tvheadend/channel/config" / uuid
            if path.exists():
                services.extend(json.loads(path.read_text()).get("services", []))
        return list(dict.fromkeys(services))

    def wait_tuners(self, seconds, cancelled, progress, preferred=""):
        deadline = time.monotonic() + seconds
        while not cancelled.is_set():
            found = self.tuners()
            if (found and (not preferred or preferred in dict(found))) or time.monotonic() >= deadline:
                return found
            progress("Looking for your satellite tuner…")
            cancelled.wait(.5)
        return []

    def connect(self, url, cancelled, progress, rediscover=False):
        saved = self.selection()
        preferred = saved.get("frontend", "") if rediscover else ""
        api = self.backend.start(url, discover=True)
        api.request("hardware/satip/discover", write=True, op="all")
        self.recover()
        found = self.wait_tuners(25 if url else 5, cancelled, progress, preferred)
        servers = []
        if (not found or (preferred and preferred not in dict(found))) and (not url or rediscover) and not cancelled.is_set():
            servers = search_servers(cancelled, progress)
            matching = [server for server in servers
                        if server.get("udn", "").removeprefix("uuid:") == saved.get("device_uuid", "").removeprefix("uuid:")
                        and saved.get("device_uuid")]
            chosen = matching[0] if len(matching) == 1 else servers[0] if len(servers) == 1 and not preferred else None
            if chosen and not cancelled.is_set():
                url = chosen["url"]
                progress("Connecting to your satellite tuner…")
                self.backend.start(url, discover=True)
                found = self.wait_tuners(25, cancelled, progress, preferred)
        return {"tuners": found, "servers": servers, "url": url}

    def tuners(self):
        api = self.backend.api()
        result = []
        devices = {}
        for server in api.request("hardware/tree", uuid="root"):
            if server.get("class") == "satip_client":
                details = flatten(server)
                for tuner in api.request("hardware/tree", uuid=server["uuid"]):
                    if tuner.get("class") == "satip_frontend_dvbs":
                        result.append((tuner["uuid"], server.get("text", "SAT-IP") + " — " + tuner.get("text", "DVB-S tuner")))
                        devices[tuner["uuid"]] = {"url": details.get("location", ""),
                                                   "device_uuid": details.get("device_uuid", "")}
        self.devices = devices
        return result

    def recover(self):
        if self.journal.exists():
            value = json.loads(self.journal.read_text())
            if (not isinstance(value, dict) or set(value) != {"uuid", "enabled", "epg", "scan_state"}
                    or not isinstance(value["uuid"], str) or not re.fullmatch(r"[0-9a-f]{32}", value["uuid"])
                    or value["scan_state"] != 0
                    or value["enabled"] not in (0, 1, 2) or value["epg"] not in (0, 1, 2, 3)):
                raise ValueError("Could not resume the interrupted channel search. Please restore a working copy of your TV settings.")
            self.backend.api().save(**value)
            self.journal.unlink()

    def prepare(self, frontend, position, cancelled=None):
        api = self.backend.api()
        self.recover()
        if api.grid("status/subscriptions"):
            raise ValueError("TV has not released the tuner yet. Wait a moment and retry this operation.")
        tuners = self.tuners()
        if frontend not in {uuid for uuid, _ in tuners}:
            raise ValueError("Selected satellite tuner is no longer available")
        if not 1 <= position <= 4:
            raise ValueError("Select a satellite input from 1 to 4.")
        networks = api.grid("mpegts/network/grid")
        matches = [node for node in networks if node.get("networkname") == "SAT-IP Desktop Astra 19.2E"]
        if len(matches) > 1:
            raise ValueError("Your satellite settings contain conflicting entries. Please restore a working copy of your TV settings.")
        network = matches[0]["uuid"] if matches else api.request(
            "mpegts/network/create", write=True, **{"class": "dvb_network_dvbs",
            "conf": {"networkname": "SAT-IP Desktop Astra 19.2E", "orbital_pos": "19.2E",
                     "skipinitscan": True, "idlescan": False, "autodiscovery": False}})["uuid"]
        # This database belongs exclusively to the desktop app. Disable other
        # frontend assignments before explicit tuning, without claiming ownership
        # of the physical tuner's other Tvheadend clients.
        for uuid, _ in tuners:
            api.save(uuid=uuid, enabled=False, ota_epg=False, initscan=False, idlescan=False)
        desired = transponders(self.tables)
        existing = [mux for mux in api.grid("mpegts/mux/grid") if mux.get("network_uuid") == network]
        known = {(int(mux.get("frequency", 0)), mux.get("polarisation")) for mux in existing}
        for mux in desired:
            if cancelled is not None and cancelled.is_set():
                raise ValueError("Channel search stopped during preparation. Choose Search for channels to try again.")
            if (mux["frequency"], mux["polarisation"]) not in known:
                api.request("mpegts/network/mux_create", write=True, uuid=network,
                            conf={**mux, "enabled": 0, "epg": 0, "scan_state": 0})
        api.save(uuid=frontend, positions=position)
        selected = False
        for entry in api.request("hardware/tree", uuid=frontend):
            node = flatten(entry)
            active = node.get("position") == position
            api.save(uuid=node["uuid"], enabled=active, networks=[network] if active else [])
            selected |= active
        if not selected:
            raise ValueError("This satellite input is unavailable. Choose another input and try again.")
        api.save(uuid=frontend, enabled=True, ota_epg=False, initscan=True, idlescan=False)
        return network

    def scan(self, frontend, position, cancelled, progress, mux_timeout=60):
        if cancelled.is_set():
            return []
        cached = self.backend.directory / "scan-results.json"
        saved = set(self.saved_services())
        retained = [entry for entry in json.loads(cached.read_text()).get("channels", [])
                    if entry.get("service_uuid") in saved] if cached.exists() else []
        progress({"phase": "prepare", "message": "Preparing channel search…"})
        network = self.prepare(frontend, position, cancelled)
        api = self.backend.api()
        muxes = [mux for mux in api.grid("mpegts/mux/grid") if mux.get("network_uuid") == network]
        # Prioritise the usual German public/commercial transponders.
        first = (11494000, 11362000, 11347000, 11582000, 11053000, 10891000, 12188000, 12545000)
        muxes.sort(key=lambda mux: first.index(int(mux.get("frequency", 0)))
                   if int(mux.get("frequency", 0)) in first else len(first))
        completed = failed = 0
        found = {}

        def report(phase, message):
            progress({"phase": phase, "completed": completed, "total": len(muxes),
                      "failed": failed, "channels": sorted(found.values(), key=lambda item: item["name"].casefold()),
                      "message": message})

        try:
            for mux in muxes:
                if cancelled.is_set():
                    break
                restore = {"uuid": mux["uuid"], "enabled": mux.get("enabled", 0),
                           "epg": mux.get("epg", 0), "scan_state": 0}
                private_json(self.journal, restore)
                message = f"Searching frequency {completed + 1} of {len(muxes)}"
                report("search", message)
                successful = False
                try:
                    started = int(time.time())
                    api.save(uuid=mux["uuid"], enabled=1, epg=0, scan_state=1)
                    deadline = time.monotonic() + mux_timeout
                    while not cancelled.wait(1) and time.monotonic() < deadline:
                        current = next((item for item in api.grid("mpegts/mux/grid") if item["uuid"] == mux["uuid"]), None)
                        if current and current.get("scan_state") == 0 and current.get("scan_last", 0) >= started:
                            successful = current.get("scan_result") in (1, 3)
                            break
                        report("search", message)
                    if successful and not cancelled.is_set():
                        report("search", "Checking channels on this frequency…")
                        for service in api.grid("mpegts/service/grid"):
                            if cancelled.is_set():
                                break
                            if service.get("multiplex_uuid") != mux["uuid"] or service.get("encrypted") is not False:
                                continue
                            streams = api.request("service/streams", uuid=service["uuid"]).get("streams", [])
                            channel = candidate(service, streams)
                            if channel:
                                found[channel["service_uuid"]] = channel
                                report("search", "Finding TV channels…")
                finally:
                    api.save(**restore)
                    self.journal.unlink()
                if cancelled.is_set():
                    break
                completed += 1
                failed += not successful
                report("search", "Searching for more channels…")
        finally:
            self.recover()
        entries = sorted(found.values(), key=lambda item: item["name"].casefold())
        catalogue = {entry["service_uuid"]: entry for entry in retained + entries}
        private_json(self.backend.directory / "scan-results.json", {"channels": list(catalogue.values())})
        message = f"{'Search stopped' if cancelled.is_set() else 'Search complete'} — {len(entries)} channels found."
        if failed:
            message += f" {failed} of {completed} frequencies could not be read."
        if not entries:
            message += " Check the satellite input and tuner connection, then try again."
        else:
            message += " Select the channels you want to watch."
        report("cancelled" if cancelled.is_set() else "complete", message)
        return entries

    def map_channels(self, selected, *, playback_safe=False):
        self.recover()
        if not selected:
            raise ValueError("Select at least one supported channel")
        api = self.backend.api()
        existing = api.grid("channel/grid")
        result = []
        services = {item["uuid"]: item for item in api.grid("mpegts/service/grid")}
        next_number = max([int(item.get("number", 0)) for item in existing] + [0]) + 1000000
        for entry in selected:
            service = services.get(entry["service_uuid"])
            current = candidate(service or {}, api.request("service/streams", uuid=entry["service_uuid"]).get("streams", []))
            if not current:
                raise ValueError("A selected channel is no longer supported. Search for channels again to update the list.")
            mapped = next((channel for channel in existing if channel.get("services") == [entry["service_uuid"]] and channel.get("enabled")), None)
            if mapped:
                uuid = mapped["uuid"]
                if not mapped.get("epgauto"):
                    api.save(uuid=uuid, epgauto=True)
            else:
                uuid = api.request("channel/create", write=True, conf={"name": entry["name"],
                                   "enabled": True, "number": next_number, "epgauto": True,
                                   "services": [entry["service_uuid"]]})["uuid"]
                next_number += 1000000
            result.append((uuid, entry["name"]))
        # Re-enable mapped muxes for playback without triggering background scans.
        muxes = {mux["uuid"]: mux for mux in api.grid("mpegts/mux/grid")} if playback_safe else {}
        for entry in selected:
            mux = muxes.get(entry["mux_uuid"], {})
            if playback_safe and mux.get("enabled") == 1 and mux.get("epg") == 1 and mux.get("scan_state", 0) == 0:
                continue  # Reordering favourites must not reconfigure the running multiplex.
            api.save(uuid=entry["mux_uuid"], enabled=1, epg=1, scan_state=0)
        private_json(self.backend.directory / "channels.json",
                     {"channels": result, "services": [entry["service_uuid"] for entry in selected]})
        return result

    def enable_epg(self, channel_ids):
        """Upgrade saved viewing channels without scanning or creating mappings."""
        if not channel_ids:
            return
        api = self.backend.api()
        chosen = set(channel_ids)
        services = set()
        for channel in api.grid("channel/grid"):
            if channel["uuid"] in chosen and channel.get("enabled"):
                if not channel.get("epgauto"):
                    api.save(uuid=channel["uuid"], epgauto=True)
                services.update(channel.get("services", []))
        muxes = {service.get("multiplex_uuid") for service in api.grid("mpegts/service/grid")
                 if service["uuid"] in services}
        for mux in api.grid("mpegts/mux/grid"):
            if mux["uuid"] in muxes and (mux.get("epg") == 0 or mux.get("enabled") != 1):
                api.save(uuid=mux["uuid"], enabled=1, epg=1, scan_state=0)
