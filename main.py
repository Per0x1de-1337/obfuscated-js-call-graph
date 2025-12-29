import asyncio
import json
import subprocess
import time
import requests
import websockets,datetime

TARGET_URL = "https://claude.ai"
SCRIPT_URL_CONTAINS = "chunk"
OUTPUT_FILE = "call_stacks.jsonl"
MAX_PAUSES = 5000 
RESUME_MODE = "resume"  

def start_chrome():
    process = subprocess.Popen([
        "google-chrome",
        "--remote-debugging-port=9222",
        "--user-data-dir=/tmp/chrome_trace_session",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-web-security",
        "--allow-running-insecure-content",
        "--disable-features=VizDisplayCompositor",
        "--disable-dev-shm-usage",
        "--no-sandbox",
        "--disable-gpu-sandbox"
    ])
    time.sleep(3)
    return process

def get_ws_url():
    tabs = requests.get("http://localhost:9222/json").json()
    return tabs[0]["webSocketDebuggerUrl"]

async def auto_breakpoint_every_line(ws_url):
    async with websockets.connect(ws_url) as ws:
        cmd_id = 0
        pause_count = 0
        call_stacks = []
        target_script_id = None
        pending_commands = {} 
        script_sources = {}
        initial_step_budget = 5

        def send(method, params=None):
            nonlocal cmd_id
            cmd = {"id": cmd_id, "method": method}
            if params:
                cmd["params"] = params
            print(f">>> [{cmd_id}] {method}: {json.dumps(params) if params else 'no params'}")
            pending_commands[cmd_id] = method 
            asyncio.create_task(ws.send(json.dumps(cmd)))
            cmd_id += 1
            return cmd["id"]

        send("Page.enable")
        send("Runtime.enable")
        send("Debugger.enable")
        await asyncio.sleep(1)

        send("Page.navigate", {"url": TARGET_URL})
        print(f"Navigating to: {TARGET_URL}")

        async for message in ws:
            data = json.loads(message)

            if "id" in data:
                response_id = data["id"]
                method = pending_commands.get(response_id, "unknown")
                result = data.get("result", {})
                print(f"<<< Response [{response_id}] {method}: {json.dumps(result, indent=2)[:200]}...")
                
                if method == "Debugger.getPossibleBreakpoints":
                    locations = result.get("locations", [])
                    print(f"GOT BREAKPOINT RESPONSE: {len(locations)} total locations")
                    import collections
                    type_counts = collections.defaultdict(int)
                    interesting = []
                    fallback = []
                    for loc in locations:
                        loc_type = loc.get("type", "unknown")
                        type_counts[loc_type] += 1
                        script_source = script_sources.get(loc["scriptId"], "")
                        col = loc.get("columnNumber", 0)
                        snippet = script_source[max(0, col - 20): col + 60]

                        if loc_type == "call":
                            loc_with_snip = dict(loc)
                            if snippet:
                                loc_with_snip["snippet"] = snippet
                            interesting.append(loc_with_snip)
                        elif loc_type in {"return"}:
                            loc_with_snip = dict(loc)
                            if snippet:
                                loc_with_snip["snippet"] = snippet
                            fallback.append(loc_with_snip)

                    print("Breakpoint types:")
                    for loc_type, count in sorted(type_counts.items()):
                        print(f"  {loc_type}: {count}")

                    if not interesting and fallback:
                        print("No call-type locations found, falling back to return-type hits")
                        interesting = fallback

                    print(f"Keeping {len(interesting)} candidate locations")
                    for loc in interesting[:5]:
                        print("  sample loc:", json.dumps(loc, indent=2))

                    for loc in interesting:
                        send("Debugger.setBreakpoint", {
                            "location": {
                                "scriptId": loc["scriptId"],
                                "lineNumber": loc["lineNumber"],
                                "columnNumber": loc.get("columnNumber")
                            }
                        })
                    print(f"All {len(interesting)} filtered breakpoints set!")
                    breakpoints_set = True
                
                elif method == "Debugger.getScriptSource":
                    source = result.get("scriptSource", "")
                    line_count = source.count('\n') + 1 if source else 0
                    print(f"Script source: {line_count} lines")
                    if target_script_id is not None:
                        script_sources[target_script_id] = source
                
                if response_id in pending_commands:
                    del pending_commands[response_id]

            if data.get("method") == "Debugger.scriptParsed":
                script_id = data["params"]["scriptId"]
                url = data["params"]["url"]

                if "page-775c1eb18de6c6aa.js" in url and "claude.ai" in url:
                    print("Found target script")
                    target_script_id = script_id
                    print(f"Target script parsed: {url} | scriptId: {script_id}")
                    
                    send("Debugger.getScriptSource", {"scriptId": target_script_id})
                    print("Getting script source...")
                    
                    send("Debugger.getPossibleBreakpoints", {
                                            "start": {
                                                "scriptId": script_id,
                                                "lineNumber": 0,
                                                "columnNumber": 0
                                            }
                                        })
                    print("Querying possible breakpoint locations...")


            elif data.get("method") == "Debugger.paused":
                params = data["params"]
                reason = params.get("reason")
                hit_breakpoints = params.get("hitBreakpoints", [])

                if hit_breakpoints:
                    print(f"Hit breakpoints: {hit_breakpoints} | reason={reason}")

                for bp_id in hit_breakpoints:
                    send("Debugger.removeBreakpoint", {"breakpointId": bp_id})

                call_frames = params["callFrames"]
                top_frame = call_frames[0] if call_frames else {}
                top_loc = top_frame.get("location", {})
                top_line = top_loc.get("lineNumber")

                if initial_step_budget > 0 and top_line == 0:
                    initial_step_budget -= 1
                    print("Stepping into wrapper to reach inner function scope")
                    send("Debugger.stepInto")
                    continue

                pause_count += 1

                stack_trace = []
                for frame in call_frames:
                    fn_name = frame["functionName"] or "(anonymous)"
                    loc = frame["location"]
                    if loc["scriptId"] == target_script_id:
                        stack_trace.append({
                            "function": fn_name,
                            "line": loc["lineNumber"],
                            "column": loc.get("columnNumber", 0),
                            "scriptId": loc["scriptId"]
                        })

                if stack_trace:
                    entry = {
                        "pause_id": pause_count,
                        "timestamp": datetime.datetime.now().isoformat(),
                        "hit_line": stack_trace[0]["line"],
                        "call_stack": stack_trace
                    }

                    with open(OUTPUT_FILE, "a", encoding="utf-8") as f:
                        f.write(json.dumps(entry, ensure_ascii=False) + "\n")

                    call_stacks.append(entry)

                    print(f"[{datetime.datetime.now()}] PAUSE #{pause_count} | Hit line {stack_trace[0]['line']} | Depth: {len(stack_trace)}")

                if pause_count >= MAX_PAUSES:
                    print(f"\nReached max pauses ({MAX_PAUSES}). Stopping.")
                    send("Debugger.disable")
                    break

                if RESUME_MODE == "resume":
                    send("Debugger.resume")
                else:
                    send("Debugger.stepOver")

            elif data.get("method") == "Debugger.resumed":
                pass

            elif data.get("method") == "Page.loadEventFired":
                print(f"[{datetime.datetime.now().isoformat()}] Page fully loaded.")


if __name__ == "__main__":
    chrome = start_chrome()
    try:
        ws_url = get_ws_url()
        print(f"Connected to: {ws_url}")
        asyncio.run(auto_breakpoint_every_line(ws_url))
    except KeyboardInterrupt:
        print("\nStopped by user")
    finally:
        chrome.terminate()
        print("Chrome terminated")