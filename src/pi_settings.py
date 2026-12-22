"""Generate Pi's managed provider while preserving user preferences and MCP servers."""
import json, os
from pathlib import Path

from src.container import REMNUX_CONTAINER, REMNUX_TIMEOUT


PI_PROVIDER       = "poetriage"
MAX_OUTPUT_TOKENS = 32768

MODEL_COMPATIBILITY = {
    "supportsDeveloperRole"    : False,
    "supportsReasoningEffort"  : True,
    "supportsUsageInStreaming" : True,
    "supportsStrictMode"       : False,
    "maxTokensField"           : "max_tokens",
}


def _read_json( path : Path ) -> dict:
    if not path.exists():
        return {}

    data = json.loads( path.read_text( encoding = "utf-8" ) )

    if not isinstance( data, dict ):
        raise ValueError( f"Pi config must be a JSON object: {path}" )

    return data


def _write_json( path : Path, data : dict ) -> None:
    temp = path.with_name( f"{path.name}.tmp-{os.getpid()}" )

    with open( temp, "w", encoding = "utf-8" ) as file:
        os.fchmod( file.fileno(), 0o600 )
        json.dump( data, file, indent = 2 )
        file.write( "\n" )

    temp.replace( path )


def _model_entry( model : dict ) -> dict:
    metadata   = model.get( "meta" ) or {}
    max_tokens = metadata.get( "max_tokens" ) or 8192

    return {
        "id"            : model[ "model_id" ],
        "name"          : model[ "label" ],
        "reasoning"     : bool( metadata.get( "reasoning" ) ),
        "input"         : metadata.get( "input" ) or [ "text" ],
        "contextWindow" : metadata.get( "context_window" ) or 131072,
        "maxTokens"     : min( max_tokens, MAX_OUTPUT_TOKENS ),
        "cost"          : metadata.get( "cost" ) or { "input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0 },
    }


def write_models_json( config_dir : Path, base_url : str, model : dict ) -> None:
    """Write only the selected provider and model. Pi resolves the key at runtime."""
    provider = {
        "baseUrl" : base_url,
        "api"     : "openai-completions",
        "apiKey"  : "$POETRIAGE_API_KEY",
        "models"  : [ _model_entry( model ) ],
        "compat"  : MODEL_COMPATIBILITY,
    }

    _write_json( config_dir / "models.json", { "providers" : { PI_PROVIDER : provider } } )


def initialize_settings_json( config_dir : Path ) -> None:
    """Pi receives the model and provider on the command line."""
    path = config_dir / "settings.json"
    data = _read_json( path )

    if path.exists() and "defaultModel" not in data and "defaultProvider" not in data:
        return

    data.pop( "defaultModel", None )
    data.pop( "defaultProvider", None )
    data.setdefault( "lastChangelogVersion", "0.84.3" )
    data.setdefault( "theme", "dark" )
    data.setdefault( "skills", [] )
    data.setdefault( "defaultThinkingLevel", "medium" )
    data.setdefault( "packages", [ "npm:pi-mcp-adapter@2.27.0" ] )

    _write_json( path, data )


def sync_mcp_json( config_dir : Path ) -> None:
    """Update the deployment arguments without replacing custom MCP servers."""
    path    = config_dir / "mcp.json"
    data    = _read_json( path )
    servers = data.setdefault( "mcpServers", {} )
    remnux  = servers.setdefault( "remnux", {} )
    args    = remnux.setdefault( "args", [ "-y", "@remnux/mcp-server@0.1.70", "--mode=docker" ] )

    remnux.setdefault( "command", "npx" )
    remnux.setdefault( "lifecycle", "lazy" )
    remnux.setdefault( "requestTimeoutMs", 900000 )
    remnux.setdefault( "directTools", False )
    remnux.setdefault( "approveTools", False )

    arguments = [ arg for arg in args if not arg.startswith( ( "--container=", "--timeout=" ) ) ]
    remnux[ "args" ] = arguments + [ f"--container={REMNUX_CONTAINER}", f"--timeout={REMNUX_TIMEOUT}" ]

    _write_json( path, data )


def generate_pi_config( config_dir : Path, base_url : str, model : dict ) -> None:
    """Prepare Pi for a single analysis using the endpoint selected by the admin."""
    config_dir.mkdir( parents = True, exist_ok = True )
    write_models_json( config_dir, base_url, model )
    initialize_settings_json( config_dir )
    sync_mcp_json( config_dir )

    auth_path = config_dir / "auth.json"
    auth      = _read_json( auth_path )

    if PI_PROVIDER in auth:
        del auth[ PI_PROVIDER ]
        _write_json( auth_path, auth )
