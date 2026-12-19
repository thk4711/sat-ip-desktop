"""Owned-backend SAT-IP setup/scanning. No appliance leases or root helpers."""
from collections.abc import Callable, Iterable
import json
from pathlib import Path
import queue
import re
import threading
import time
from typing import Any

from satip_desktop.core.satellites import (
    DEFAULT_SATELLITE,
    available_satellites,
    network_name,
    normalize_orbital_pos,
    priority_frequencies,
    transponders,
)
from satip_desktop.core.backend import candidate as service_candidate

from .local_backend import private_json, source_url
from .discovery import search_servers
from .languages import normalize_language
from .logos import build_service_ref


def candidate(service: dict[str, Any], streams: list[dict[str, Any]]) -> dict[str, Any] | None:
    channel = service_candidate(service, streams, languages=None)
    if channel:
        for track in channel["audio_tracks"]:
            track["language"] = normalize_language(track["language"])
        channel["languages"] = sorted({track["language"] for track in channel["audio_tracks"]})
    return channel


def flatten(node: dict[str, Any]) -> dict[str, Any]:
    return {"uuid": node["uuid"], **{p["id"]: p.get("value") for p in node.get("params", [])}}


def service_ref_for(
    service: dict[str, Any],
    mux: dict[str, Any],
    orbital_pos: str,
    video: str = "",
) -> str:
    """Compute a DVB-S Enigma2/Tvheadend service reference from Tvheadend metadata."""
    stype = service.get("dvb_servicetype")
    if not isinstance(stype, int) or isinstance(stype, bool) or stype <= 0:
        stype = 0x19 if video == "h264" else 0x01
    sid = service.get("sid")
    tsid = mux.get("tsid") if mux.get("tsid") is not None else service.get("tsid")
    onid = mux.get("onid") if mux.get("onid") is not None else service.get("onid")
    return build_service_ref(stype, sid, tsid, onid, orbital_pos)


def format_input_status(entries: list[dict[str, Any]]) -> dict[str, str]:
    """Extract formatted signal strength, SNR, error and bitrate metrics from status/inputs."""
    if not entries:
        return {}
    active = next((item for item in entries if item.get("subs", 0) > 0), None)
    if active is None:
        active = next((item for item in entries if item.get("signal") or item.get("snr")), None)
    if active is None:
        return {}
    result: dict[str, str] = {}
    name = active.get("input")
    if isinstance(name, str) and name.strip():
        result["tuner"] = name.strip()
    signal = active.get("signal")
    signal_scale = active.get("signal_scale")
    if isinstance(signal, (int, float)):
        if signal_scale == 1:
            pct = max(0, min(100, round(signal / 65535 * 100)))
            result["signal"] = f"{pct}%"
        elif signal_scale == 2:
            result["signal"] = f"{signal / 1000:.1f} dBm"
    snr = active.get("snr")
    snr_scale = active.get("snr_scale")
    if isinstance(snr, (int, float)):
        if snr_scale == 1:
            pct = max(0, min(100, round(snr / 65535 * 100)))
            result["snr"] = f"{pct}%"
        elif snr_scale == 2:
            result["snr"] = f"{snr / 1000:.1f} dB"
    bps = active.get("bps")
    if isinstance(bps, (int, float)) and bps > 0:
        result["input_bitrate"] = (f"{bps / 1_000_000:.2f} Mbps" if bps >= 1_000_000
                                   else f"{round(bps / 1000)} kbps")
    ber = active.get("ber")
    unc = active.get("unc")
    parts = []
    if isinstance(ber, int) and ber >= 0:
        parts.append(f"BER {ber}")
    if isinstance(unc, int) and unc >= 0:
        parts.append(f"UNC {unc}")
    if parts:
        result["errors"] = " · ".join(parts)
    return result


class Receiver:
    def __init__(self, backend: Any, tables: str | Path) -> None:
        self.backend, self.tables = backend, Path(tables)
        self.journal: Path = backend.directory / "scan-rollback.json"
        self.devices: dict[str, dict[str, str]] = {}

    def selection(self) -> dict[str, Any]:
        path = self.backend.directory / "source.json"
        value = json.loads(path.read_text()) if path.exists() else {}
        if not isinstance(value, dict):
            raise ValueError("Cannot read your saved tuner. Please check your TV settings.")
        source_url(value.get("url", ""))
        if type(value.get("position", 1)) is not int or not 1 <= value.get("position", 1) <= 4:
            raise ValueError("Cannot read your saved satellite input.")
        if "satellites" in value:
            sat_map = value["satellites"]
            if not isinstance(sat_map, dict):
                raise ValueError("Cannot read your saved satellite selection.")
            normalized: dict[str, str] = {}
            for key, pos in sat_map.items():
                if not isinstance(key, str) or key not in ("1", "2", "3", "4") or not isinstance(pos, str):
                    raise ValueError("Cannot read your saved satellite selection.")
                try:
                    normalized[key] = normalize_orbital_pos(pos)
                except ValueError:
                    raise ValueError("Cannot read your saved satellite selection.") from None
            value = {**value, "satellites": normalized}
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

    def satellite_for(self, position: int, selection: dict[str, Any] | None = None) -> str:
        saved = self.selection() if selection is None else selection
        sat_map = saved.get("satellites")
        if isinstance(sat_map, dict) and str(position) in sat_map:
            return normalize_orbital_pos(sat_map[str(position)])
        return DEFAULT_SATELLITE

    def available_satellites(self) -> list[dict[str, str]]:
        return available_satellites(self.tables)

    def remember(
        self,
        frontend: str,
        name: str,
        position: int,
        satellite: str | None = None,
        satellites: dict[str, str] | None = None,
    ) -> None:
        device = self.devices.get(frontend, {})
        previous = self.selection()
        value: dict[str, Any] = {
            "url": device.get("url") or self.backend.source or previous.get("url", ""),
            "frontend": frontend, "name": name, "position": position,
            "device_uuid": device.get("device_uuid", previous.get("device_uuid", "")),
        }
        if satellite is not None or satellites is not None or "satellites" in previous:
            sat_map = dict(previous.get("satellites", {}))
            if satellites is not None:
                for key, pos in satellites.items():
                    if str(key) in ("1", "2", "3", "4"):
                        sat_map[str(key)] = normalize_orbital_pos(pos)
            if satellite is not None:
                sat_map[str(position)] = normalize_orbital_pos(satellite)
            value["satellites"] = sat_map
        private_json(self.backend.directory / "source.json", value)

    def saved_services(self) -> list[str]:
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

    def wait_tuners(self, seconds: float, cancelled: threading.Event, progress: Callable[[str], Any], preferred: str = "") -> list[tuple[str, str]]:
        deadline = time.monotonic() + seconds
        while not cancelled.is_set():
            found = self.tuners()
            if (found and (not preferred or preferred in dict(found))) or time.monotonic() >= deadline:
                return found
            progress("Looking for your satellite tuner…")
            cancelled.wait(.5)
        return []

    def connect(self, url: str, cancelled: threading.Event, progress: Callable[[str], Any], rediscover: bool = False) -> dict[str, Any]:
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

    def tuners(self) -> list[tuple[str, str]]:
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

    def sibling_frontends(self, frontend: str) -> list[str]:
        device = self.devices.get(frontend)
        if not device:
            return []
        device_uuid = device.get("device_uuid", "")
        url = device.get("url", "")
        siblings = []
        for uuid, info in self.devices.items():
            if uuid == frontend:
                continue
            if (device_uuid and info.get("device_uuid") == device_uuid) or (
                    not device_uuid and url and info.get("url") == url):
                siblings.append(uuid)
        return sorted(siblings)

    @staticmethod
    def _valid_mux_restore(value: Any) -> bool:
        return (isinstance(value, dict) and set(value) == {"uuid", "enabled", "epg", "scan_state"}
                and isinstance(value["uuid"], str) and bool(re.fullmatch(r"[0-9a-f]{32}", value["uuid"]))
                and value["scan_state"] == 0
                and value["enabled"] in (0, 1, 2) and value["epg"] in (0, 1, 2, 3))

    def recover(self) -> None:
        if not self.journal.exists():
            return
        value = json.loads(self.journal.read_text())
        api = self.backend.api()
        if self._valid_mux_restore(value):
            api.save(**value)
            self.journal.unlink()
            return
        if (isinstance(value, dict) and set(value) == {"muxes", "frontends"}
                and isinstance(value["muxes"], list) and isinstance(value["frontends"], list)
                and all(self._valid_mux_restore(item) for item in value["muxes"])
                and all(isinstance(fe, str) and bool(re.fullmatch(r"[0-9a-f]{32}", fe))
                        for fe in value["frontends"])):
            for item in value["muxes"]:
                api.save(**item)
            for fe in value["frontends"]:
                api.save(uuid=fe, enabled=False, ota_epg=False, initscan=False, idlescan=False)
            self.journal.unlink()
            return
        raise ValueError("Could not resume the interrupted channel search. Please restore a working copy of your TV settings.")

    def prepare(
        self,
        frontend: str,
        position: int,
        cancelled: threading.Event | None = None,
        *,
        satellite: str | None = None,
    ) -> str:
        api = self.backend.api()
        self.recover()
        if api.grid("status/subscriptions"):
            raise ValueError("TV has not released the tuner yet. Wait a moment and retry this operation.")
        tuners = self.tuners()
        if frontend not in {uuid for uuid, _ in tuners}:
            raise ValueError("Selected satellite tuner is no longer available")
        if not 1 <= position <= 4:
            raise ValueError("Select a satellite input from 1 to 4.")
        sat = normalize_orbital_pos(satellite) if satellite is not None else self.satellite_for(position)
        target_name = network_name(sat)
        networks = api.grid("mpegts/network/grid")
        matches = [node for node in networks if node.get("networkname") == target_name]
        if len(matches) > 1:
            raise ValueError("Your satellite settings contain conflicting entries. Please restore a working copy of your TV settings.")
        network = matches[0]["uuid"] if matches else api.request(
            "mpegts/network/create", write=True, **{"class": "dvb_network_dvbs",
            "conf": {"networkname": target_name, "orbital_pos": sat,
                     "skipinitscan": True, "idlescan": False, "autodiscovery": False}})["uuid"]
        # This database belongs exclusively to the desktop app. Disable other
        # frontend assignments before explicit tuning, without claiming ownership
        # of the physical tuner's other Tvheadend clients.
        for uuid, _ in tuners:
            api.save(uuid=uuid, enabled=False, ota_epg=False, initscan=False, idlescan=False)
        desired = transponders(self.tables, sat)
        existing = [mux for mux in api.grid("mpegts/mux/grid") if mux.get("network_uuid") == network]
        known = {(int(mux.get("frequency", 0)), mux.get("polarisation")) for mux in existing}
        for mux in desired:
            if cancelled is not None and cancelled.is_set():
                raise ValueError("Channel search stopped during preparation. Choose Search for channels to try again.")
            if (mux["frequency"], mux["polarisation"]) not in known:
                api.request("mpegts/network/mux_create", write=True, uuid=network,
                            conf={**mux, "enabled": 0, "epg": 0, "scan_state": 0})
        # Map every configured DiSEqC input whose network exists so multi-satellite
        # favourites zap seamlessly across inputs without re-preparing.
        network_by_name = {node.get("networkname"): node["uuid"] for node in networks if node.get("networkname")}
        network_by_name[target_name] = network
        position_networks: dict[int, str] = {position: network}
        saved_sats = self.selection().get("satellites", {})
        if isinstance(saved_sats, dict):
            for key, other_sat in saved_sats.items():
                pos_int = int(key)
                if pos_int == position:
                    continue
                other_uuid = network_by_name.get(network_name(other_sat))
                if other_uuid:
                    position_networks[pos_int] = other_uuid
        api.save(uuid=frontend, positions=max(position_networks))
        selected = False
        for entry in api.request("hardware/tree", uuid=frontend):
            node = flatten(entry)
            node_pos = node.get("position")
            mapped_network = position_networks.get(node_pos) if isinstance(node_pos, int) else None
            active = mapped_network is not None
            api.save(uuid=node["uuid"], enabled=active, networks=[mapped_network] if mapped_network else [])
            if node_pos == position:
                selected = True
        if not selected:
            raise ValueError("This satellite input is unavailable. Choose another input and try again.")
        api.save(uuid=frontend, enabled=True, ota_epg=False, initscan=True, idlescan=False)
        return network

    @staticmethod
    def _mux_status(api: Any, mux_uuid: str) -> dict[str, Any] | None:
        response = api.request("idnode/load", uuid=mux_uuid)
        if isinstance(response, dict):
            entries = response.get("entries")
            if isinstance(entries, list) and entries and isinstance(entries[0], dict) and "params" in entries[0]:
                return flatten(entries[0])
        return next((item for item in api.grid("mpegts/mux/grid") if item["uuid"] == mux_uuid), None)

    def _enable_extra_frontend(self, api: Any, frontend: str, position: int, network: str) -> bool:
        api.save(uuid=frontend, positions=position)
        selected = False
        for entry in api.request("hardware/tree", uuid=frontend):
            node = flatten(entry)
            active = node.get("position") == position
            api.save(uuid=node["uuid"], enabled=active, networks=[network] if active else [])
            selected |= active
        if selected:
            api.save(uuid=frontend, enabled=True, ota_epg=False, initscan=True, idlescan=False)
        return selected

    def scan(
        self,
        frontend: str,
        position: int,
        cancelled: threading.Event,
        progress: Callable[[dict[str, Any]], Any],
        mux_timeout: float = 60,
        *,
        satellite: str | None = None,
        mode: str = "full",
        parallel: bool = False,
    ) -> list[dict[str, Any]]:
        if mode not in ("full", "quick"):
            raise ValueError("Invalid channel search mode")
        if cancelled.is_set():
            return []
        sat = normalize_orbital_pos(satellite) if satellite is not None else self.satellite_for(position)
        cached = self.backend.directory / "scan-results.json"
        saved = set(self.saved_services())
        retained = [
            entry for entry in (json.loads(cached.read_text()).get("channels", []) if cached.exists() else [])
            if entry.get("service_uuid") in saved or entry.get("satellite", DEFAULT_SATELLITE) != sat
        ]
        progress({"phase": "prepare", "message": "Preparing channel search…"})
        network = self.prepare(frontend, position, cancelled, satellite=sat)
        api = self.backend.api()
        muxes = [mux for mux in api.grid("mpegts/mux/grid") if mux.get("network_uuid") == network]
        first = priority_frequencies(sat)
        if mode == "quick" and first:
            priority_set = set(first)
            quick_muxes = [mux for mux in muxes if int(mux.get("frequency", 0)) in priority_set]
            if quick_muxes:
                muxes = quick_muxes
        muxes.sort(key=lambda mux: first.index(int(mux.get("frequency", 0)))
                   if int(mux.get("frequency", 0)) in first else len(first))
        completed = failed = 0
        found: dict[str, dict[str, Any]] = {}
        state_lock = threading.Lock()
        active_restores: dict[str, dict[str, Any]] = {}
        extra_frontends: list[str] = []

        def report(phase: str, message: str) -> None:
            progress({"phase": phase, "completed": completed, "total": len(muxes),
                      "failed": failed, "channels": sorted(found.values(), key=lambda item: item["name"].casefold()),
                      "message": message})

        def write_journal() -> None:
            if not extra_frontends and len(active_restores) == 1:
                private_json(self.journal, next(iter(active_restores.values())))
            elif active_restores or extra_frontends:
                private_json(self.journal, {"muxes": list(active_restores.values()),
                                            "frontends": list(extra_frontends)})
            elif self.journal.exists():
                self.journal.unlink()

        def scan_one(mux: dict[str, Any], worker_count: int) -> None:
            nonlocal completed, failed
            restore = {"uuid": mux["uuid"], "enabled": mux.get("enabled", 0),
                       "epg": mux.get("epg", 0), "scan_state": 0}
            with state_lock:
                if cancelled.is_set():
                    return
                active_restores[mux["uuid"]] = restore
                write_journal()
                index = min(len(muxes), completed + len(active_restores))
                message = (f"Searching {len(active_restores)} frequencies ({completed} of {len(muxes)} done)"
                           if worker_count > 1 else f"Searching frequency {index} of {len(muxes)}")
                report("search", message)
            successful = False
            mux_info: dict[str, Any] = mux
            try:
                started = int(time.time())
                api.save(uuid=mux["uuid"], enabled=1, epg=0, scan_state=1)
                deadline = time.monotonic() + mux_timeout
                while not cancelled.wait(0.5) and time.monotonic() < deadline:
                    current = self._mux_status(api, mux["uuid"])
                    if current and current.get("scan_state") == 0 and current.get("scan_last", 0) >= started:
                        mux_info = current
                        successful = current.get("scan_result") in (1, 3)
                        break
                    with state_lock:
                        report("search", message)
                if successful and not cancelled.is_set():
                    with state_lock:
                        report("search", "Checking channels on this frequency…")
                    for service in api.grid("mpegts/service/grid"):
                        if cancelled.is_set():
                            break
                        if service.get("multiplex_uuid") != mux["uuid"] or service.get("encrypted") is not False:
                            continue
                        streams = api.request("service/streams", uuid=service["uuid"]).get("streams", [])
                        channel = candidate(service, streams)
                        if channel:
                            channel["satellite"] = sat
                            channel["position"] = position
                            ref = service_ref_for(service, mux_info, sat, channel.get("video", ""))
                            if ref:
                                channel["service_ref"] = ref
                            with state_lock:
                                found[channel["service_uuid"]] = channel
                                report("search", "Finding TV channels…")
            finally:
                api.save(**restore)
                with state_lock:
                    active_restores.pop(mux["uuid"], None)
                    write_journal()
            if cancelled.is_set():
                return
            with state_lock:
                completed += 1
                failed += not successful
                report("search", "Searching for more channels…")

        try:
            if parallel and len(muxes) > 1:
                for sibling in self.sibling_frontends(frontend)[:3]:
                    if cancelled.is_set():
                        break
                    if self._enable_extra_frontend(api, sibling, position, network):
                        extra_frontends.append(sibling)
                        with state_lock:
                            write_journal()
            worker_count = min(1 + len(extra_frontends), len(muxes)) if extra_frontends else 1
            if worker_count <= 1:
                for mux in muxes:
                    if cancelled.is_set():
                        break
                    scan_one(mux, 1)
            else:
                work: queue.Queue[dict[str, Any]] = queue.Queue()
                for mux in muxes:
                    work.put(mux)
                worker_error: list[BaseException] = []

                def worker() -> None:
                    while not cancelled.is_set():
                        try:
                            mux = work.get_nowait()
                        except queue.Empty:
                            return
                        try:
                            scan_one(mux, worker_count)
                        except BaseException as exc:  # pragma: no cover - surfaced below
                            with state_lock:
                                if not worker_error:
                                    worker_error.append(exc)
                            cancelled.set()
                            return

                threads = [threading.Thread(target=worker, name=f"receiver-scan-{i}")
                           for i in range(worker_count)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
                if worker_error:
                    raise worker_error[0]
        finally:
            for fe in list(extra_frontends):
                api.save(uuid=fe, enabled=False, ota_epg=False, initscan=False, idlescan=False)
            extra_frontends.clear()
            with state_lock:
                write_journal()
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

    def map_channels(self, selected: list[dict[str, Any]], *, playback_safe: bool = False) -> list[tuple[str, str]]:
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

    def enable_epg(self, channel_ids: Iterable[str]) -> None:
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

    def channel_service_refs(self, channel_ids: Iterable[str] | None = None) -> dict[str, str]:
        """Resolve Tvheadend channel UUID -> DVB service reference (SRP) for logo lookup."""
        refs: dict[str, str] = {}
        wanted = set(channel_ids) if channel_ids is not None else None

        # 1. Fast local lookup from cached scan-results.json + channels.json.
        scan_path = self.backend.directory / "scan-results.json"
        chan_path = self.backend.directory / "channels.json"
        service_refs_by_svc: dict[str, str] = {}
        if scan_path.exists():
            try:
                for entry in json.loads(scan_path.read_text(encoding="utf-8")).get("channels", []):
                    svc = entry.get("service_uuid")
                    ref = entry.get("service_ref")
                    if isinstance(svc, str) and isinstance(ref, str) and ref:
                        service_refs_by_svc[svc] = ref
            except (OSError, ValueError, TypeError, AttributeError):
                pass
        if chan_path.exists() and service_refs_by_svc:
            try:
                saved = json.loads(chan_path.read_text(encoding="utf-8"))
                chans = saved.get("channels", [])
                svcs = saved.get("services", [])
                if len(chans) == len(svcs):
                    for item, svc in zip(chans, svcs, strict=True):
                        uuid = item[0] if isinstance(item, (list, tuple)) and item else ""
                        if uuid and (wanted is None or uuid in wanted) and svc in service_refs_by_svc:
                            refs[uuid] = service_refs_by_svc[svc]
            except (OSError, ValueError, TypeError, AttributeError):
                pass

        if wanted is not None and wanted.issubset(refs):
            return refs
        if not getattr(self.backend, "running", False) or not hasattr(self.backend, "api"):
            return refs

        # 2. Enrich missing channels (e.g. older profiles) from the live Tvheadend API.
        try:
            api = self.backend.api()
            networks = {
                node["uuid"]: node.get("orbital_pos", DEFAULT_SATELLITE)
                for node in api.grid("mpegts/network/grid")
                if isinstance(node, dict) and node.get("uuid")
            }
            muxes = {
                node["uuid"]: node
                for node in api.grid("mpegts/mux/grid")
                if isinstance(node, dict) and node.get("uuid")
            }
            services = {
                node["uuid"]: node
                for node in api.grid("mpegts/service/grid")
                if isinstance(node, dict) and node.get("uuid")
            }
            for channel in api.grid("channel/grid"):
                uuid = channel.get("uuid", "")
                if not uuid or uuid in refs or (wanted is not None and uuid not in wanted):
                    continue
                for svc_uuid in channel.get("services", []):
                    svc = services.get(svc_uuid)
                    if not svc:
                        continue
                    mux = muxes.get(svc.get("multiplex_uuid", ""), {})
                    orbital = networks.get(mux.get("network_uuid", ""), DEFAULT_SATELLITE)
                    ref = service_ref_for(svc, mux, str(orbital or DEFAULT_SATELLITE))
                    if ref:
                        refs[uuid] = ref
                        break
        except Exception:
            pass
        return refs
