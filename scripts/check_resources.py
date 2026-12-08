"""Check what this server offers beyond tools: resources and prompts. Read-only.

Usage:
    uv run python scripts/check_resources.py    # writes resources_check.json here

It starts the server as a child program, the way Claude Desktop does, and asks it
over stdin/stdout for resources/list and resources/templates/list, then reads each
fixed resource, plus each template filled in with your newest dive's activity_id.
No Node or MCP Inspector needed. Nothing here includes GPS.
"""
import asyncio
import json
import os
import sys

from mcp.client import Client
from mcp.client.stdio import StdioServerParameters

OUT = "resources_check.json"


async def main() -> None:
    # Pass your whole environment on: the SDK only forwards a few variables by default,
    # which would drop your Garmin API key.
    server = StdioServerParameters(command=sys.executable, args=["-m", "garmin_mcp.server"], env=dict(os.environ))
    report: dict = {}
    async with Client(server) as client:
        listed = await client.list_resources()
        templates = await client.list_resource_templates()
        report["resources/list"] = [r.model_dump(exclude_none=True) for r in listed.resources]
        report["resources/templates/list"] = [t.model_dump(exclude_none=True) for t in templates.resource_templates]

        uris = [str(r.uri) for r in listed.resources]
        newest_id = None
        if templates.resource_templates:
            called = await client.call_tool("list_dives", {})
            if called.is_error:
                report["list_dives error"] = [c.model_dump(exclude_none=True) for c in called.content]
            else:
                newest_id = str(called.structured_content["result"][0]["activity_id"])
                uris += [t.uri_template.replace("{activity_id}", newest_id) for t in templates.resource_templates]

        report["resources/read"] = {}
        for uri in uris:
            try:
                read = await client.read_resource(uri)
                report["resources/read"][uri] = [c.model_dump(exclude_none=True) for c in read.contents]
            except Exception as e:  # keep going, and record what the server said
                report["resources/read"][uri] = {"error": str(e)}
        report["prompts/list"] = [p.model_dump(exclude_none=True) for p in (await client.list_prompts()).prompts]
        report["prompts/get"] = {}
        for p in (await client.list_prompts()).prompts:
            try:
                args = {"activity_id": newest_id} if newest_id and any(a.name == "activity_id" for a in p.arguments or []) else {}
                got = await client.get_prompt(p.name, args)  # optional arguments left out; activity_id = newest dive
                report["prompts/get"][p.name] = [m.model_dump(exclude_none=True) for m in got.messages]
            except Exception as e:  # e.g. a prompt with a required argument
                report["prompts/get"][p.name] = {"error": str(e)}
    with open(OUT, "w") as f:
        json.dump(report, f, indent=2, default=str)
    print(f"{len(report['resources/list'])} resource(s), {len(report['resources/templates/list'])} template(s), "
          f"{len(report['prompts/list'])} prompt(s). Saved to {OUT}")


asyncio.run(main())
