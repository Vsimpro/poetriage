"""
*   This file has been slopped. Beware!
*   -Vs1m, 07/2026
"""
import json, sqlite3, urllib.error, urllib.request

from datetime    import datetime
from flask      import Blueprint, g, jsonify, request

from api.database import main    as sqlite
from api.database import queries as sqlite_queries

from api.endpoints import (
    admin_required,
    generate_password_hash,
    login_required,
    row_to_user_dict,
)

from src.model_settings import (
    MODEL_TAGS,
    add_allowed_model,
    default_model,
    get_active_endpoint,
    list_endpoints,
    list_models,
    save_endpoint,
    update_allowed_model,
)


ENDPOINT = "/api/admin"
ADMIN_BP = Blueprint( "admin", __name__, url_prefix = ENDPOINT )


def _now() -> str:
    return datetime.now().isoformat()


def _models_url( base_url : str ) -> str:
    return base_url.rstrip( "/" ) + "/models"


def _per_million( price ) -> float:
    """
    Convert an OpenRouter per-token price string to USD per million tokens.

    Args:
        price (str | None) : Per-token price as reported by the endpoint.

    Returns:
        float : Price per million tokens, 0.0 when missing or invalid.
    """
    try:
        return round( float( price or 0 ) * 1_000_000, 6 )

    except ( TypeError, ValueError ):
        return 0.0


def _short_label( model_id : str ) -> str:
    """
    Derive a readable label from a bare model ID. Local runtimes such
    as llama.cpp report path-style IDs and no name field at all.

    Args:
        model_id (str) : Raw model ID from the endpoint.

    Returns:
        str : Last path segment with quant noise softened.
    """
    label = model_id.rsplit( "/", 1 )[ -1 ]

    quant = ""
    if ":" in label:
        label, quant = label.rsplit( ":", 1 )
        quant = f" {quant}"

    if label.endswith( "-GGUF" ):
        label = label[ :-5 ]

    return label + quant


def _normalize_discovered_model( item : dict ) -> dict | None:
    model_id = item.get( "id" )

    if not model_id:
        return None

    pricing        = item.get( "pricing" ) or {}
    top            = item.get( "top_provider" ) or {}
    limit          = item.get( "limit" ) or {}
    context_window = item.get( "context_length" ) or limit.get( "context" )
    max_tokens     = top.get( "max_completion_tokens" ) or limit.get( "output" )
    modalities     = ( item.get( "architecture" ) or {} ).get( "input_modalities" ) or [ "text" ]
    supported      = [ m for m in modalities if m in ( "text", "image" ) ] or [ "text" ]

    if not max_tokens and item.get( "owned_by" ) == "llamacpp":
        max_tokens = context_window

    return {
        "model_id"       : model_id,
        "label"          : item.get( "name" ) or _short_label( model_id ),
        "context_window" : context_window,
        "max_tokens"     : max_tokens,
        "reasoning"      : "reasoning" in ( item.get( "supported_parameters" ) or [] ),
        "input"          : supported,
        "cost"           : {
            "input"      : _per_million( pricing.get( "prompt" ) ),
            "output"     : _per_million( pricing.get( "completion" ) ),
            "cacheRead"  : _per_million( pricing.get( "input_cache_read" ) ),
            "cacheWrite" : 0,
        },
    }


def _discover_models( endpoint : dict | None ) -> list[dict]:
    if not endpoint:
        raise ValueError( "Configure an inference endpoint first." )

    api_key       = endpoint[ "api_key" ]
    headers       = { "User-Agent" : "poetriage/1.0" }
    model_request = urllib.request.Request( _models_url( endpoint[ "base_url" ] ), headers = headers )

    if api_key:
        model_request.add_unredirected_header( "Authorization", f"Bearer {api_key}" )

    with urllib.request.urlopen( model_request, timeout = 30 ) as response:
        payload = json.loads( response.read().decode( "utf-8" ) )

    models = payload.get( "data", [] ) if isinstance( payload, dict ) else []

    result = []
    for item in models:
        normalized = _normalize_discovered_model( item )

        if normalized:
            result.append( normalized )

    return result


@ADMIN_BP.route( "/users",  methods = [ "GET" ] )
@ADMIN_BP.route( "/users/", methods = [ "GET" ] )
@login_required
@admin_required
def list_users():
    """
    Endpoint:
        GET /api/admin/users

    Returns:
        200 list of user dicts (password_hash omitted)
    """
    try:
        rows = sqlite.query_database( sqlite_queries.Users.get_all_users )
    except sqlite3.Error as e:
        print( f"[ADMIN][!] List users failed. Error: ", e )
        return jsonify( { "status" : "error" } ), 500

    users = [ row_to_user_dict( r ) for r in rows ]
    return jsonify( users ), 200


@ADMIN_BP.route( "/users",  methods = [ "POST" ] )
@ADMIN_BP.route( "/users/", methods = [ "POST" ] )
@login_required
@admin_required
def create_user():
    """
    Endpoint:
        POST /api/admin/users

    Body (JSON):
        {"username": str, "password": str}

    Returns:
        201 user dict
        406 missing fields
        400 password too short
        409 username already exists
    """
    data     : dict = request.get_json( silent = True ) or { }
    username  : str = data.get( "username" )
    password  : str = data.get( "password" )

    if not username or not password:
        return jsonify( { "status" : "required fields not met" } ), 406

    if len( password ) < 8:
        return jsonify( { "status" : "error", "error" : "Password must be at least 8 characters" } ), 400

    # Pre-check username uniqueness (the existing insert_data helper
    # swallows IntegrityError into a generic False, so we cannot rely
    # on it returning a useful signal).
    existing = sqlite.query_database(
        sqlite_queries.Users.get_user_by_username,
        ( username, ),
    )

    if existing:
        return jsonify( { "status" : "error", "error" : "Username already exists" } ), 409

    password_hash = generate_password_hash( password )
    insert_tuple  = sqlite_queries.create_user_insert_tuple(
        username      = username,
        password_hash = password_hash,
        is_admin      = 0,
        is_active     = 1,
    )

    try:
        ok = sqlite.insert_data( sqlite_queries.Users.insert_user, insert_tuple )
    except sqlite3.Error as e:
        # The existing helper swallows IntegrityError into a generic False,
        # so this branch is rarely hit. Pre-check above handles username dupes.
        print( f"[ADMIN][!] Insert user failed. Error: ", e )
        return jsonify( { "status" : "error" } ), 500

    if not ok:
        return jsonify( { "status" : "error" } ), 500

    # Look up the row we just created so we can return the canonical record.
    rows = sqlite.query_database(
        sqlite_queries.Users.get_user_by_username,
        ( username, ),
    )

    if not rows:
        return jsonify( { "status" : "error" } ), 500

    return jsonify( row_to_user_dict( rows[ 0 ] ) ), 201


@ADMIN_BP.route( "/users/<user_id>",  methods = [ "PATCH" ] )
@ADMIN_BP.route( "/users/<user_id>/", methods = [ "PATCH" ] )
@login_required
@admin_required
def update_user( user_id : str ):
    """
    Endpoint:
        PATCH /api/admin/users/<user_id>

    Body (JSON):
        {"is_active": bool}

    Returns:
        200 updated user dict
        400 missing field / self-deactivation
        403 target is admin
        404 user not found
    """
    data     : dict = request.get_json( silent = True ) or { }

    if "is_active" not in data:
        return jsonify( { "status" : "required fields not met" } ), 406

    if user_id == g.current_user[ "id" ]:
        return jsonify( { "status" : "error", "error" : "Cannot deactivate self" } ), 400

    is_active : bool = bool( data[ "is_active" ] )

    rows = sqlite.query_database(
        sqlite_queries.Users.get_user_by_id,
        ( user_id, ),
    )

    if not rows:
        return jsonify( { "status" : "error", "error" : "User not found" } ), 404

    if rows[ 0 ][ 3 ]:
        return jsonify( { "status" : "error", "error" : "Cannot modify admin accounts" } ), 403

    try:
        ok = sqlite.update_data(
            sqlite_queries.Users.update_user_active,
            ( int( is_active ), user_id ),
        )
    except sqlite3.Error as e:
        print( f"[ADMIN][!] Update user failed. Error: ", e )
        return jsonify( { "status" : "error" } ), 500

    if not ok:
        return jsonify( { "status" : "error" } ), 500

    # Re-read to return the canonical record.
    rows = sqlite.query_database(
        sqlite_queries.Users.get_user_by_id,
        ( user_id, ),
    )

    return jsonify( row_to_user_dict( rows[ 0 ] ) ), 200


@ADMIN_BP.route( "/settings",  methods = [ "GET", "PATCH" ] )
@ADMIN_BP.route( "/settings/", methods = [ "GET", "PATCH" ] )
@login_required
@admin_required
def endpoint_settings():
    """
    Endpoint:
        GET   /api/admin/settings
        PATCH /api/admin/settings   api_key: null keeps the saved key, "" clears it.

    Returns:
        200 endpoint state (api key is never returned, only a last-4 hint)
        400 invalid settings, 409 endpoint in use
    """
    if request.method == "GET":
        return _endpoint_response()

    data = request.get_json( silent = True )

    if not isinstance( data, dict ) or not isinstance( data.get( "base_url" ), str ):
        return jsonify({ "status" : "error", "error" : "Base URL is required." }), 400

    api_key = data.get( "api_key" )
    if api_key is not None and not isinstance( api_key, str ):
        return jsonify({ "status" : "error", "error" : "Invalid API key." }), 400

    try:
        save_endpoint( data[ "base_url" ], api_key )

    except ValueError as error:
        return jsonify({ "status" : "error", "error" : str( error ) }), 400

    except RuntimeError as error:
        return jsonify({ "status" : "error", "error" : str( error ) }), 409

    return _endpoint_response()


def _endpoint_response():
    endpoint = get_active_endpoint() or {}
    api_key  = endpoint.get( "api_key" ) or ""

    return jsonify({
        "base_url"     : endpoint.get( "base_url", "" ),
        "api_key_set"  : bool( api_key ),
        "api_key_hint" : f"...{api_key[-4:]}" if len( api_key ) > 4 else None,
        "endpoints"    : list_endpoints(),
    }), 200


@ADMIN_BP.route( "/models",  methods = [ "GET" ] )
@ADMIN_BP.route( "/models/", methods = [ "GET" ] )
@login_required
@admin_required
def get_allowed_models():
    return jsonify({
        "default_model" : default_model(),
        "tags"          : MODEL_TAGS,
        "models"        : list_models(),
    }), 200


@ADMIN_BP.route( "/models/discover",  methods = [ "POST" ] )
@ADMIN_BP.route( "/models/discover/", methods = [ "POST" ] )
@login_required
@admin_required
def discover_models():
    try:
        return jsonify( _discover_models( get_active_endpoint() ) ), 200

    except ValueError as e:
        return jsonify( { "status" : "error", "error" : str( e ) } ), 400

    except urllib.error.HTTPError as e:
        print( f"[ADMIN][!] Model discovery failed. Error: ", e )
        return jsonify( { "status" : "error", "error" : f"Endpoint returned HTTP {e.code}." } ), 502

    except ( urllib.error.URLError, json.JSONDecodeError ) as e:
        print( f"[ADMIN][!] Model discovery failed. Error: ", e )
        return jsonify( { "status" : "error", "error" : "Could not reach endpoint." } ), 502


@ADMIN_BP.route( "/models",  methods = [ "POST" ] )
@ADMIN_BP.route( "/models/", methods = [ "POST" ] )
@login_required
@admin_required
def add_model():
    data     : dict = request.get_json( silent = True ) or {}
    model_id : str  = ( data.get( "model_id" ) or "" ).strip()

    if not model_id:
        return jsonify( { "status" : "required fields not met" } ), 406

    try:
        endpoint = get_active_endpoint()
        models   = _discover_models( endpoint )
        found    = next( ( item for item in models if item[ "model_id" ] == model_id ), None )

    except ValueError as e:
        return jsonify( { "status" : "error", "error" : str( e ) } ), 400

    except urllib.error.HTTPError as e:
        print( f"[ADMIN][!] Model validation discovery failed. Error: ", e )
        return jsonify( { "status" : "error", "error" : f"Endpoint returned HTTP {e.code}." } ), 502

    except ( urllib.error.URLError, json.JSONDecodeError ) as e:
        print( f"[ADMIN][!] Model validation discovery failed. Error: ", e )
        return jsonify( { "status" : "error", "error" : "Could not reach endpoint." } ), 502

    if not found:
        return jsonify( { "status" : "error", "error" : "Model was not found from provider discovery." } ), 400

    try:
        add_allowed_model( endpoint[ "id" ], found, data.get( "label" ) or found[ "label" ], data.get( "tags", [] ) )

    except ValueError as error:
        return jsonify({ "status" : "error", "error" : str( error ) }), 409

    return jsonify({
        "default_model" : default_model(),
        "tags"          : MODEL_TAGS,
        "models"        : list_models(),
    }), 201


@ADMIN_BP.route( "/models/<path:model_id>",  methods = [ "PATCH" ] )
@ADMIN_BP.route( "/models/<path:model_id>/", methods = [ "PATCH" ] )
@login_required
@admin_required
def update_model( model_id : str ):
    data : dict = request.get_json( silent = True ) or {}
    is_default = bool( data.get( "is_default", False ) )
    is_enabled = True if is_default else bool( data.get( "is_enabled", True ) )

    try:
        update_allowed_model(
            model_id    = model_id,
            label       = data.get( "label" ),
            is_enabled  = is_enabled,
            is_default  = is_default,
            tags        = data.get( "tags" ) or [],
        )

    except ValueError as e:
        return jsonify( { "status" : "error", "error" : str( e ) } ), 400

    return jsonify({
        "default_model" : default_model(),
        "tags"          : MODEL_TAGS,
        "models"        : list_models(),
    }), 200
