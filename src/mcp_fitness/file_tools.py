"""File-returning replacements for upstream tools that save to the server's disk.

``download_activity_file`` and ``download_course_gpx`` keep their names and
arguments, so prompts keep working, but now hand the file back to the caller:
inline text (paged) plus an HTTPS download link. ``set_fit_download_dir`` is
meaningless on a remote server and is removed.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from typing import Optional, Union

import anyio
from mcp.server.fastmcp import FastMCP

from garmin_mcp.tool_annotations import annotations_for

from .downloads import DownloadStore
from .mcp_app import UserClientRouter  # noqa: F401  (documented dependency)

MIME = {
    "gpx": "application/gpx+xml",
    "tcx": "application/vnd.garmin.tcx+xml",
    "csv": "text/csv",
    "fit": "application/octet-stream",
}
TEXT_FORMATS = {"gpx", "tcx", "csv"}
DEFAULT_INLINE_CHARS = 60_000


def gpx_summary(text: str) -> dict:
    """Cheap facts about a GPX/TCX body, so huge files stay useful when not inlined."""
    pts = re.findall(r'<trkpt[^>]*lat="?\'?(-?[\d.]+)["\']?[^>]*lon="?\'?(-?[\d.]+)', text)
    if not pts:
        pts = re.findall(r"<trkpt[^>]*lat=['\"](-?[\d.]+)['\"][^>]*lon=['\"](-?[\d.]+)", text)
    out = {"track_points": len(pts)}
    if pts:
        lats, lons = [float(a) for a, _ in pts], [float(b) for _, b in pts]
        out["bounds"] = {"min_lat": min(lats), "max_lat": max(lats),
                         "min_lon": min(lons), "max_lon": max(lons)}
    times = re.findall(r"<time>([^<]+)</time>", text)
    if times:
        out["first_time"], out["last_time"] = times[0], times[-1]
    eles = [float(e) for e in re.findall(r"<ele>(-?[\d.]+)</ele>", text)]
    if eles:
        out["elevation_min_m"], out["elevation_max_m"] = min(eles), max(eles)
    return out


def package(store: DownloadStore, public_url: str, filename: str, payload: bytes,
            fmt: str, include_content: bool, offset: int, max_chars: int) -> str:
    token = store.put(filename, payload, MIME.get(fmt, "application/octet-stream"))
    info: dict = {
        "filename": filename,
        "size_bytes": len(payload),
        "download_url": f"{public_url}/files/{token}/{filename}",
        "download_url_expires_in_minutes": store.ttl // 60,
    }
    if fmt not in TEXT_FORMATS:
        info["content"] = None
        info["note"] = (
            "Binary file: not inlined. Open download_url to fetch it, or use "
            "get_activity_fit_data / get_activity_fit_messages to analyse a FIT file."
        )
        return json.dumps(info, indent=2)
    text = payload.decode("utf-8", errors="replace")
    if fmt in ("gpx", "tcx"):
        info["summary"] = gpx_summary(text)
    if include_content:
        max_chars = max(1000, min(int(max_chars), 200_000))
        offset = max(0, int(offset))
        chunk = text[offset:offset + max_chars]
        info["content"] = chunk
        info["content_range"] = [offset, offset + len(chunk)]
        info["total_chars"] = len(text)
        if offset + len(chunk) < len(text):
            info["next_offset"] = offset + len(chunk)
            info["note"] = (
                "Content truncated. Call again with offset=next_offset to read the "
                "rest, or share download_url with the user."
            )
    return json.dumps(info, indent=2)


def register_file_tools(fastmcp: FastMCP, client, store: DownloadStore, public_url: str) -> None:
    from garmin_mcp import activity_analysis
    from garminconnect import Garmin

    manager = fastmcp._tool_manager
    upstream_course = manager.get_tool("download_course_gpx")
    upstream_course_fn = upstream_course.fn if upstream_course else None
    for name in ("download_activity_file", "download_course_gpx", "set_fit_download_dir"):
        if manager.get_tool(name):
            manager.remove_tool(name)

    def tool(name):
        return fastmcp.tool(name=name, annotations=annotations_for(name), structured_output=False)

    @tool("download_activity_file")
    async def download_activity_file(
        activity_id: Union[int, str],
        format: str = "gpx",
        include_content: bool = True,
        offset: int = 0,
        max_chars: int = DEFAULT_INLINE_CHARS,
    ) -> str:
        """Get an activity as a file: GPX (route), TCX, CSV or the original FIT.

        Returns a temporary HTTPS download link and, for gpx/tcx/csv, the file text
        itself (paged) so you can read it directly. Nothing is saved on the server
        for good; links expire after an hour.

        Args:
            activity_id: Garmin activity ID
            format: One of gpx (default), tcx, csv, fit
            include_content: Include the file text in the answer (gpx/tcx/csv)
            offset: Character offset to start from when reading a long file
            max_chars: Max characters of file text returned per call (default 60000)
        """
        try:
            fmt = str(format).strip().lower()
            formats = {
                "fit": Garmin.ActivityDownloadFormat.ORIGINAL,
                "gpx": Garmin.ActivityDownloadFormat.GPX,
                "tcx": Garmin.ActivityDownloadFormat.TCX,
                "csv": Garmin.ActivityDownloadFormat.CSV,
            }
            if fmt not in formats:
                return json.dumps({"error": f"Invalid format '{format}'.",
                                   "valid_formats": list(formats)}, indent=2)
            activity_id = int(activity_id)
            data = client.download_activity(activity_id, dl_fmt=formats[fmt])
            if not data:
                return f"No {fmt} data returned for activity {activity_id}"
            payload = bytes(data)
            if fmt == "fit":
                payload = activity_analysis._extract_fit_bytes(payload)
            return package(store, public_url, f"{activity_id}.{fmt}", payload, fmt,
                           include_content, offset, max_chars)
        except Exception as e:  # noqa: BLE001 - reported to the model
            return f"Error downloading activity {activity_id}: {e}"

    if upstream_course_fn is not None:

        @tool("download_course_gpx")
        async def download_course_gpx(
            course_id: int,
            include_content: bool = True,
            offset: int = 0,
            max_chars: int = DEFAULT_INLINE_CHARS,
        ) -> str:
            """Get a Garmin Connect course as a GPX file (link + text).

            Args:
                course_id: Garmin course ID
                include_content: Include the GPX text in the answer
                offset: Character offset to start from when reading a long file
                max_chars: Max characters of GPX text returned per call (default 60000)
            """
            tmp = tempfile.mkdtemp(prefix="course-")
            try:
                raw = await upstream_course_fn(course_id=course_id, output_path=tmp)
                try:
                    meta = json.loads(raw)
                except ValueError:
                    return raw  # upstream error text
                if meta.get("status") != "success":
                    return raw
                payload = await anyio.Path(meta["gpx_path"]).read_bytes()
                result = json.loads(package(
                    store, public_url, f"course-{int(course_id)}.gpx", payload, "gpx",
                    include_content, offset, max_chars))
                result.update({k: meta[k] for k in ("name", "waypoints_count", "track_points_count") if k in meta})
                return json.dumps(result, indent=2)
            except Exception as e:  # noqa: BLE001
                return f"Error downloading course GPX: {e}"
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
