"""Synthetic Poolside HTTP/WebSocket service for isolated end-to-end tests."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any, cast

from aiohttp import WSMsgType, web

SYNTHETIC_TOKEN = "synthetic-token"
SYNTHETIC_USERNAME = "synthetic-owner"
SYNTHETIC_PASSWORD = "Synthetic-Test-Password-2026!"
_FIXTURES = Path(__file__).parents[1] / "fixtures"


def _fixture(name: str) -> dict[str, Any]:
    """Load a synthetic fixture for each isolated service instance."""
    return cast("dict[str, Any]", json.loads((_FIXTURES / name).read_text()))


class FakePoolsideService:
    """Stateful fake that implements only the confirmed application boundary."""

    def __init__(self) -> None:
        """Initialize isolated state and request history."""
        self.config = _fixture("user_config.json")
        self.states = _fixture("states.json")
        self.desired = _fixture("desired.json")
        self.config["Sites"][0]["EquipmentItems"].extend(
            [
                {"UUID": "pressure-one", "Name": "Filter Pressure", "Type": "Pressure Sensor"},
                {"UUID": "estimate-water", "Name": "Test Estimate Water", "Type": "Thermistor"},
                {"UUID": "estimate-air", "Name": "Test Estimate Ambient", "Type": "Thermistor"},
            ]
        )
        self.states["states"].extend(
            [
                {"entityUuid": "pressure-one", "item": "PressurePSI", "state": "12.5"},
                {"entityUuid": "estimate-water", "item": "Temperature", "state": "72"},
                {"entityUuid": "estimate-air", "item": "Temperature", "state": "55"},
            ]
        )
        self._add_body_topology()
        self.requests: list[dict[str, Any]] = []
        self.websockets: set[web.WebSocketResponse] = set()

    def _add_body_topology(self) -> None:
        """Add a connected Pool/Spa graph to the isolated browser fixture only."""
        site = self.config["Sites"][0]
        site["BodiesOfWater"] = [
            {"UUID": "synthetic-pool", "Name": "Pool", "Type": "Pool"},
            {
                "UUID": "synthetic-spa",
                "Name": "Spa",
                "Type": "Spa",
                "Spillover": {"ConnectedThings": [{"UUID": "synthetic-pool"}]},
            },
        ]
        bodies = {
            "light-one": "synthetic-pool",
            "filter-one": "synthetic-pool",
            "heat-one": "synthetic-spa",
            "jets-restricted": "synthetic-spa",
        }
        for control in site["Controls"]:
            if control["UUID"] in bodies:
                control["BodyOfWater"] = bodies[control["UUID"]]
        pool_filter = next(
            control for control in site["Controls"] if control["UUID"] == "filter-one"
        )
        spa_filter = deepcopy(pool_filter)
        spa_filter.update(
            {"UUID": "spa-filter", "Name": "Spa Filter", "BodyOfWater": "synthetic-spa"}
        )
        site["Controls"].append(spa_filter)
        pool_desired = next(
            state for state in self.desired["DesiredStates"] if state["ControlUUID"] == "filter-one"
        )
        spa_desired = deepcopy(pool_desired)
        spa_desired.update({"ControlUUID": "spa-filter", "Status": "OFF"})
        self.desired["DesiredStates"].append(spa_desired)
        site["Controls"].append(
            {
                "UUID": "pool-preheat",
                "Name": "Pool Test Heater",
                "Type": "HeatingControl",
                "BodyOfWater": "synthetic-pool",
            }
        )
        self.desired["DesiredStates"].append(
            {"ControlUUID": "pool-preheat", "Status": "OFF", "SetPoint": 90}
        )
        next(
            state for state in self.desired["DesiredStates"] if state["ControlUUID"] == "heat-one"
        )["Status"] = "OFF"

    def application(self) -> web.Application:
        """Build an aiohttp application without global mutable state."""
        application = web.Application()
        application.add_routes(
            [
                web.get("/health", self.health),
                web.get("/test/state", self.browser_state),
                web.post("/api/jsonrpc/v1", self.rpc),
                web.get("/websocket", self.websocket),
            ]
        )
        return application

    async def health(self, _request: web.Request) -> web.Response:
        """Expose container health without authentication or internal data."""
        return web.json_response({"status": "ok"})

    async def browser_state(self, _request: web.Request) -> web.Response:
        """Expose synthetic state for browser assertions in the isolated test network."""
        return web.json_response({"desired": self.desired})

    @staticmethod
    def _authorized(request: web.Request) -> bool:
        """Require the synthetic credential on application endpoints."""
        return request.headers.get("Authorization") == f"Bearer {SYNTHETIC_TOKEN}"

    async def rpc(self, request: web.Request) -> web.Response:  # noqa: C901, PLR0912
        """Handle confirmed JSON-RPC calls and mutate only synthetic Controls."""
        try:
            payload = await request.json()
        except json.JSONDecodeError:
            return web.json_response({"error": "invalid_json"}, status=400)
        self.requests.append(deepcopy(payload))
        method = payload.get("method")
        params = payload.get("params", {})
        result: Any
        if method == "User.login":
            return self._login_response(payload, params)
        if method == "User.refreshToken":
            return web.json_response(
                {
                    "jsonrpc": "2.0",
                    "id": payload.get("id"),
                    "result": {
                        "accessToken": SYNTHETIC_TOKEN,
                        "refreshToken": SYNTHETIC_TOKEN,
                    },
                }
            )
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        if method == "ping":
            result = True
        elif method == "User.getConfig":
            result = self.config
        elif method == "Site.getStates":
            result = self.states
        elif method == "Site.getDesiredState":
            result = self.desired
        elif method == "Site.getAllConfig":
            result = {
                "ControlBasedProcedures": [
                    {
                        "FlowUUID": "synthetic-body-flow",
                        "Procedures": [
                            {"ControlUUID": "filter-one"},
                            {"ControlUUID": "spa-filter"},
                        ],
                    }
                ],
                "FlowBasedProcedures": [{"FlowUUID": "synthetic-body-flow"}],
            }
        elif method == "Site.runFlowSwitchProcedure":
            body_uuid = params.get("BodyOfWaterUUID")
            if body_uuid not in {"synthetic-pool", "synthetic-spa"}:
                result = False
            else:
                self._merge_desired(
                    [
                        {
                            "ControlUUID": "filter-one",
                            "Status": "ON" if body_uuid == "synthetic-pool" else "OFF",
                        },
                        {
                            "ControlUUID": "spa-filter",
                            "Status": "ON" if body_uuid == "synthetic-spa" else "OFF",
                        },
                    ]
                )
                await self._broadcast("Site.setDesiredState", {"changed": True})
                result = True
        elif method == "Site.setDesiredState2":
            records = params.get("DesiredStates", [])
            self._merge_desired(records)
            await self._broadcast("Site.setDesiredState", {"changed": True})
            result = True
        elif method == "Site.setTheme" and params.get("Status") == "ON":
            self._activate_theme(params.get("UUID"))
            await self._broadcast("Device.setConfig", {"changed": True})
            result = True
        else:
            return web.json_response(
                {
                    "error": {"code": -32601, "message": "method_not_found"},
                    "id": payload.get("id"),
                    "jsonrpc": "2.0",
                }
            )
        return web.json_response(
            {
                "id": payload.get("id"),
                "jsonrpc": "2.0",
                "result": result,
                "traceId": payload.get("traceId"),
            }
        )

    @staticmethod
    def _login_response(payload: dict[str, Any], params: Any) -> web.Response:
        """Issue the synthetic token only for the isolated test account."""
        if not isinstance(params, dict):
            params = {}
        if (
            params.get("email") != SYNTHETIC_USERNAME
            or params.get("password") != SYNTHETIC_PASSWORD
        ):
            return web.json_response(
                {
                    "error": {"code": 403, "message": "Authentication failed"},
                    "id": payload.get("id"),
                    "jsonrpc": "2.0",
                }
            )
        return web.json_response(
            {
                "id": payload.get("id"),
                "jsonrpc": "2.0",
                "result": {
                    "accessToken": SYNTHETIC_TOKEN,
                    "refreshToken": SYNTHETIC_TOKEN,
                },
                "traceId": payload.get("traceId"),
            }
        )

    def _merge_desired(self, records: Any) -> None:
        """Merge synthetic desired records by Control UUID."""
        if not isinstance(records, list):
            return
        indexed = {
            row.get("ControlUUID"): row
            for row in self.desired["DesiredStates"]
            if isinstance(row, dict)
        }
        for record in records:
            if isinstance(record, dict) and record.get("ControlUUID") in indexed:
                indexed[record["ControlUUID"]].update(deepcopy(record))

    def _activate_theme(self, theme_uuid: Any) -> None:
        """Mark exactly one synthetic Theme active."""
        for theme in self.config["Sites"][0]["Themes"]:
            theme["isWorking"] = theme.get("UUID") == theme_uuid

    async def websocket(self, request: web.Request) -> web.StreamResponse:
        """Open an authenticated push channel."""
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        websocket = web.WebSocketResponse(heartbeat=30)
        await websocket.prepare(request)
        self.websockets.add(websocket)
        await websocket.send_json({"method": "Connection.activate", "params": {}})
        try:
            async for message in websocket:
                if message.type is WSMsgType.ERROR:
                    break
        finally:
            self.websockets.discard(websocket)
        return websocket

    async def _broadcast(self, method: str, params: dict[str, Any]) -> None:
        """Push a synthetic update to every currently connected client."""
        for websocket in tuple(self.websockets):
            await websocket.send_json({"method": method, "params": params})


def main() -> None:
    """Run the synthetic service for Docker development and browser E2E."""
    web.run_app(FakePoolsideService().application(), host="0.0.0.0", port=8080)


if __name__ == "__main__":
    main()
