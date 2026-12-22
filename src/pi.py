import sys, os, json, subprocess, time

from datetime import datetime
from pathlib import Path

from src.pi_settings import PI_PROVIDER


ROOT         = Path(__file__).resolve().parents[1]
PI_CONFIG    = Path( os.getenv( "PI_CODING_AGENT_DIR", ROOT / "data" / "pi-agent" ) )
PI_SESSIONS  = Path( os.getenv( "PI_CODING_AGENT_SESSION_DIR", ROOT / "data" / "pi-sessions" ) )
REPORT_TOOL  = Path( os.getenv( "PI_REPORT_TOOL", ROOT / "pi-report-tool" / "index.ts" ) )
MCP_CONFIG   = PI_CONFIG / "mcp.json"


# Session input tracking.
PI_SECTION     = None
THINKING       = {"thinking", "thinking_delta", "reasoning", "reasoning_delta"}
TOOLING        = {"toolcall_delta", "toolcall_update"}
CONVERSATION   = ""
FINAL_USAGE    = None
USAGE_TOTAL    = None
REPORT_DETAILS = None

# Run outcome tracking for precise failure reporting.
STOP_REASON    = None
ERROR_MESSAGE  = None
REPORT_ATTEMPTS = 0

# Temporary tool-call logging (JSONL, per analysis run). Remove this
# block together with _snip/_tool_log and their track_pi_event branches
# once the improvement runs are done.
TOOL_LOG    = None
TOOL_STARTS = {}

RESET = "\033[0m"
COLORS = {
    "thinking": "\033[90m",  # gray
    "toolcall": "\033[36m",  # cyan
    "answer":   "\033[32m",  # green
    "label":    "\033[35m",  # magenta
}


def colorize(text: str, color: str) -> str:
    supports_color = (
        sys.stdout.isatty()
        and os.getenv("NO_COLOR") is None
        and os.getenv("TERM") != "dumb"
    )

    if not supports_color:
        return text

    return f"{COLORS[color]}{text}{RESET}"


def get_usage( total : dict | None, usage : dict ):
    if total is None: total = {}

    for key, value in usage.items():
        if key == "cost" and isinstance( value, dict ):
            total.setdefault( "cost", {} )
            
            for cost_key, cost_value in value.items():
                if isinstance( cost_value, ( int, float ) ):
                    total["cost"][cost_key] = total["cost"].get( cost_key, 0 ) + cost_value

            continue
        
        if isinstance( value, ( int, float ) ):
            total[key] = total.get( key, 0 ) + value

    return total


def _snip( value, limit : int = 500 ) -> str:
    """
    Render an event payload as a capped string.

    Args:
        value (any) : Raw tool argument or result payload.
        limit (int) : Maximum characters kept before truncation.

    Returns:
        str : Compact string form, marked when truncated.
    """
    if not isinstance( value, str ):
        value = json.dumps( value, default = str )

    if len( value ) <= limit:
        return value

    return value[ :limit ] + f"...[snipped {len( value ) - limit} chars]"


def _tool_log( event : dict ) -> None:
    """
    Append one JSONL line to the open tool log. Logging is a temporary
    instrument and must never fail an analysis run.
    """
    if TOOL_LOG is None:
        return

    entry = { "ts": datetime.now().isoformat( timespec = "seconds" ), **event }

    try:
        TOOL_LOG.write( json.dumps( entry, default = str ) + "\n" )
        TOOL_LOG.flush()

    except ( OSError, ValueError ) as error:
        print( f"[PI][!] Tool log write failed. Error: {error}" )


def track_pi_event( data : dict ):
    global FINAL_USAGE
    global USAGE_TOTAL
    global REPORT_DETAILS
    global STOP_REASON
    global ERROR_MESSAGE
    global REPORT_ATTEMPTS

    if data.get( "type" ) == "message_end":
        message = data.get( "message", {} )
        usage   = message.get( "usage" )

        if message.get( "role" ) == "assistant" and isinstance( usage, dict ):
            FINAL_USAGE    = usage
            USAGE_TOTAL     = get_usage( USAGE_TOTAL, usage )
            STOP_REASON     = message.get( "stopReason" )
            ERROR_MESSAGE   = message.get( "errorMessage" )

            cost = usage.get( "cost" )

            cost_total = None
            if isinstance( cost, dict ):
                cost_total = cost.get( "total" )

            _tool_log({
                "event"      : "turn_end",
                "tokens"     : usage.get( "totalTokens" ),
                "cost"       : cost_total,
                "stop_reason": STOP_REASON,
            })

    if data.get( "type" ) == "tool_execution_start":
        TOOL_STARTS[ data.get( "toolCallId" ) ] = time.monotonic()

        if data.get( "toolName" ) == "submit_structured_report":
            REPORT_ATTEMPTS += 1

        _tool_log({
            "event" : "tool_start",
            "tool"  : data.get( "toolName" ),
            "args"  : _snip( data.get( "args" ) ),
        })

    if data.get( "type" ) == "tool_execution_end":
        result = data.get( "result", {} )

        started_at = TOOL_STARTS.pop( data.get( "toolCallId" ), None )

        duration = None
        if started_at is not None:
            duration = round( time.monotonic() - started_at, 1 )

        _tool_log({
            "event"      : "tool_end",
            "tool"       : data.get( "toolName" ),
            "is_error"   : bool( data.get( "isError" ) ),
            "duration_s" : duration,
            "result"     : _snip( result ),
        })

        if (
            data.get( "toolName" ) == "submit_structured_report"
            and data.get( "isError" ) is False
            and isinstance( result.get( "details" ), dict )
        ):
            REPORT_DETAILS = result["details"]


def parse_pi_out( line : str ):
    try:
    
        data = json.loads( line )
        track_pi_event( data )
        event = data.get(
            "assistantMessageEvent", 
            {}
        )
        
    except json.JSONDecodeError:
        return
    
    global PI_SECTION
    global CONVERSATION
        
    _type   = event.get("type", "")
    _delta  = event.get("delta")
    _section = (
        "thinking"      if _type in THINKING
        else "toolcall" if _type in TOOLING
        else "answer"
    )

    # Tool calls
    if _type == "toolcall_start":
        PI_SECTION = "toolcall"
        print( colorize( f"\n[+][toolcall:\t{event.get('toolName', 'unknown')}]\n", "label", ), end="", flush=True, )
        return

    if _type == "toolcall_end":
        PI_SECTION = None
        return

    # No message.
    if not _delta:
        return

    # Messages observed.
    if _section != PI_SECTION:
        PI_SECTION = _section
        if _section == "thinking":
            print(colorize("\n[%]\n", "thinking"), end="", flush=True)

        if _section == "toolcall":
            print(colorize("\n<[+]\n ", "toolcall"), end="", flush=True)
        
        if _section == "answer":
            print("", end="", flush=True)

    CONVERSATION += _delta
    print(colorize(_delta, _section), end="", flush=True)
    # Todo, make this print optional.


def pi_env( api_key : str | None ) -> dict:
    """Pi requires a placeholder even for local servers that ignore authentication."""
    return {
        **os.environ,
        "POETRIAGE_API_KEY"          : api_key or "not-required",
        "PI_CODING_AGENT_DIR"        : str( PI_CONFIG   ),
        "PI_CODING_AGENT_SESSION_DIR": str( PI_SESSIONS ),
    }


def run_pi( system_prompt : str, prompt : str, model : str, api_key : str | None, log_path : Path | None = None ) -> dict:
    """
    Pi agent wrapper.

    Args:
        system_prompt (str)          : The system prompt for this run.
        prompt        (str)          : The user prompt for this run.
        model         (str)          : What model we wish to use.
        api_key       (str | None)   : Credential for the selected endpoint.
        log_path      (Path | None) : Optional JSONL file for temporary tool-call logging.

    Returns:
        tuple( stdout : str, stderr : str )
    """

    global CONVERSATION
    global FINAL_USAGE
    global USAGE_TOTAL
    global REPORT_DETAILS
    global TOOL_LOG
    global TOOL_STARTS
    global STOP_REASON
    global ERROR_MESSAGE
    global REPORT_ATTEMPTS

    CONVERSATION   = ""
    FINAL_USAGE    = None
    USAGE_TOTAL    = None
    REPORT_DETAILS = None
    TOOL_LOG       = None
    TOOL_STARTS    = {}
    STOP_REASON    = None
    ERROR_MESSAGE  = None
    REPORT_ATTEMPTS = 0

    command = [
        "pi", "-p",
        "--mode",     "json",
        "--model",    model,
        "--provider", PI_PROVIDER,
        "--extension", str( REPORT_TOOL ),
        "--mcp-config", str( MCP_CONFIG ),
        "--system-prompt", system_prompt,
        "--approve",

        "--no-builtin-tools",
        "--no-context-files",
        "--no-skills",
        "--no-prompt-templates",
        "--no-themes",
        "--no-session",

        prompt
    ]
    
    stdout_lines = []

    if log_path is not None:
        log_path.parent.mkdir( parents = True, exist_ok = True )
        TOOL_LOG = open( log_path, "w", encoding = "utf-8" )

        _tool_log({
            "event"    : "run_start",
            "model"    : model,
            "provider" : PI_PROVIDER,
        })

    process = subprocess.Popen(
        command,
        stdout  = subprocess.PIPE,
        stderr  = subprocess.PIPE,
        text    = True,
        bufsize = 1,
        env     = pi_env( api_key )
    )

    # Parase stdout
    for line in process.stdout:
        stdout_lines.append( line )
        parse_pi_out( line )

    stderr      = process.stderr.read()
    return_code = process.wait()

    _tool_log({
        "event"       : "run_end",
        "return_code" : return_code,
        "stderr"      : _snip( stderr ),
    })

    if TOOL_LOG:
        TOOL_LOG.close()

    TOOL_LOG = None

    return {
        "conversation"   : CONVERSATION,
        "raw_stdout"     : "".join( stdout_lines ),
        "return_code"    : return_code,
        "stderr"         : stderr,
        "provider"       : PI_PROVIDER,
        "model"          : model,
        "command"        : command,
        "report_tool"    : str( REPORT_TOOL ),
        "report_tool_exists" : REPORT_TOOL.exists(),
        "mcp_config"     : str( MCP_CONFIG ),
        "mcp_config_exists" : MCP_CONFIG.exists(),
        "usage"          : {
            "total"         : USAGE_TOTAL,
            "final_message" : FINAL_USAGE,
        },
        "report_details" : REPORT_DETAILS,
        "stop_reason"    : STOP_REASON,
        "error_message"  : ERROR_MESSAGE,
        "output_tokens"  : ( FINAL_USAGE or {} ).get( "output" ),
        "report_attempts"    : REPORT_ATTEMPTS,
        "report_submitted"    : REPORT_DETAILS is not None,
    }
