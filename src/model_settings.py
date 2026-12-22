import json

from datetime import datetime
from urllib.parse import urlsplit

from api.database import main as sqlite
from api.database import queries as sqlite_queries


MODEL_TAGS = [ "recommended", "cheap", "fast", "quality", "experimental" ]


def _model_dict( row, default_model : str | None = None ) -> dict:
    tags = []
    try:
        parsed = json.loads( row[ 4 ] or "[]" )
        if isinstance( parsed, list ):
            tags = [ tag for tag in parsed if tag in MODEL_TAGS ]

    except json.JSONDecodeError:
        tags = []

    meta = None
    try:
        parsed_meta = json.loads( row[ 7 ] or "null" )
        if isinstance( parsed_meta, dict ):
            meta = parsed_meta

    except json.JSONDecodeError:
        meta = None

    return {
        "id"         : row[ 0 ],
        "model_id"   : row[ 1 ],
        "label"      : row[ 2 ] or row[ 1 ],
        "is_enabled" : bool( row[ 3 ] ),
        "tags"       : tags,
        "meta"       : meta,
        "is_default" : row[ 1 ] == default_model,
        "created_at" : row[ 5 ],
        "updated_at" : row[ 6 ],
    }


def _tags_json( tags ) -> str:
    if not isinstance( tags, list ):
        return "[]"

    clean = []
    for tag in tags:
        if tag in MODEL_TAGS and tag not in clean:
            clean.append( tag )

    return json.dumps( clean )


def initialize_inference_tables() -> None:
    """Create empty inference tables without seeding models or credentials."""
    endpoints = sqlite_queries.InferenceEndpoints
    models    = sqlite_queries.AllowedModels

    with sqlite.transaction() as connection:
        connection.execute( endpoints.create_endpoints_table )
        connection.execute( endpoints.create_active_endpoint_index )
        connection.execute( models.create_allowed_models_table )

        if "endpoint_id" not in sqlite.get_table_columns( "AllowedModels" ):
            raise RuntimeError( "Rebuild the legacy inference tables before starting Poetriage. See README.md." )


def get_active_endpoint() -> dict | None:
    """Return the active endpoint, including its private credential."""
    rows = sqlite.query_database( sqlite_queries.InferenceEndpoints.get_active_endpoint )

    if not rows:
        return None

    endpoint_id, base_url, api_key, default_model = rows[ 0 ]

    return {
        "id"            : endpoint_id,
        "base_url"      : base_url,
        "api_key"       : api_key,
        "default_model" : default_model,
    }


def list_endpoints() -> list[dict]:
    """List saved URLs without selecting credentials."""
    rows = sqlite.query_database( sqlite_queries.InferenceEndpoints.get_saved_endpoints )
    return [ { "base_url" : url, "api_key_set" : bool( has_key ) } for url, has_key in rows ]


def _validate_endpoint_url( base_url : str ) -> str:
    base_url = base_url.strip().rstrip( "/" )
    endpoint = urlsplit( base_url )

    if endpoint.scheme not in ( "http", "https" ) or not endpoint.hostname or endpoint.port == 0:
        raise ValueError( "Enter an HTTP or HTTPS base URL." )

    if endpoint.username is not None or endpoint.query or endpoint.fragment:
        raise ValueError( "Remove credentials, query parameters and fragments from the base URL." )

    if "\\" in base_url or any( character.isspace() for character in base_url ):
        raise ValueError( "Invalid endpoint URL." )

    return base_url


def save_endpoint( base_url : str, api_key : str | None = None ) -> None:
    """Activate a URL. None keeps its own key, an empty string clears it."""
    if api_key and ( not api_key.isascii() or not api_key.isprintable() ):
        raise ValueError( "Invalid characters in API key." )

    base_url   = _validate_endpoint_url( base_url )
    queries    = sqlite_queries.InferenceEndpoints
    parameters = { "base_url" : base_url, "api_key" : api_key }

    with sqlite.transaction() as connection:
        blocked = connection.execute( queries.endpoint_switch_blocked, ( base_url, ) ).fetchone()

        if blocked:
            raise RuntimeError( "Cannot switch endpoints while analyses are queued or running." )

        connection.execute( queries.deactivate_endpoint )
        connection.execute( queries.save_endpoint, parameters )


def default_model() -> str | None:
    endpoint = get_active_endpoint()
    return endpoint[ "default_model" ] if endpoint else None


def list_models( enabled_only : bool = False ) -> list[dict]:
    endpoint = get_active_endpoint()

    if not endpoint:
        return []

    queries = sqlite_queries.AllowedModels
    query   = queries.get_enabled_models if enabled_only else queries.get_all_models
    rows    = sqlite.query_database( query, ( endpoint[ "id" ], ) )

    return [ _model_dict( row, endpoint[ "default_model" ] ) for row in rows ]


def get_allowed_model( endpoint : dict, model_id : str ) -> dict | None:
    query = sqlite_queries.AllowedModels.get_model_by_model_id
    rows  = sqlite.query_database( query, ( endpoint[ "id" ], model_id ) )

    return _model_dict( rows[ 0 ], endpoint[ "default_model" ] ) if rows else None


def resolve_inference( model_id : str | None = None ) -> tuple[dict, dict]:
    """Resolve an enabled model and its endpoint together."""
    endpoint = get_active_endpoint()

    if not endpoint or not endpoint[ "default_model" ]:
        raise ValueError( "Inference is not configured." )

    selected = model_id or endpoint[ "default_model" ]
    model    = get_allowed_model( endpoint, selected )

    if not model or not model[ "is_enabled" ]:
        raise ValueError( "Selected model is not enabled." )

    return endpoint, model


def _require_active_endpoint( endpoint_id : int ) -> dict:
    endpoint = get_active_endpoint()

    if not endpoint or endpoint[ "id" ] != endpoint_id:
        raise ValueError( "The inference endpoint changed. Refresh and retry." )

    return endpoint


def queue_analysis( endpoint_id : int, file_id : str, model_id : str ) -> str:
    """Recheck the upload's endpoint under the same write lock as the job insert."""
    job = sqlite_queries.create_analysis_job_insert_tuple( file_id, model = model_id )

    with sqlite.transaction() as connection:
        endpoint = _require_active_endpoint( endpoint_id )
        model    = get_allowed_model( endpoint, model_id )

        if not model or not model[ "is_enabled" ]:
            raise ValueError( "Selected model is not enabled." )

        connection.execute( sqlite_queries.AnalysisJobs.insert_analysis_job, job )

    return job[ 0 ]


def add_allowed_model( endpoint_id : int, model : dict, label : str, tags : list ) -> None:
    """Register a discovered model and use the first one as the endpoint default."""
    model_id = model[ "model_id" ]
    values   = sqlite_queries.create_allowed_model_insert_tuple( endpoint_id, model_id, label, _tags_json( tags ), json.dumps( model ) )

    with sqlite.transaction() as connection:
        endpoint = _require_active_endpoint( endpoint_id )
        connection.execute( sqlite_queries.AllowedModels.insert_model, values )

        if not endpoint[ "default_model" ]:
            connection.execute( sqlite_queries.InferenceEndpoints.set_default_model, ( model_id, endpoint_id ) )


def update_allowed_model( model_id : str, label : str | None, is_enabled : bool, tags : list, is_default : bool ) -> None:
    """Update model preferences and default selection together."""
    queries = sqlite_queries.AllowedModels

    with sqlite.transaction() as connection:
        endpoint = get_active_endpoint()
        current  = get_allowed_model( endpoint, model_id ) if endpoint else None

        if not current:
            raise ValueError( "Model not found." )

        if current[ "is_default" ] and not is_enabled:
            raise ValueError( "Default model cannot be disabled." )

        endpoint_id = endpoint[ "id" ]
        values      = ( label or model_id, int( is_enabled ), _tags_json( tags ), datetime.now().isoformat(), current[ "id" ] )

        disabling = current[ "is_enabled" ] and not is_enabled
        if disabling and connection.execute( queries.count_enabled_models, ( endpoint_id, ) ).fetchone()[ 0 ] <= 1:
            raise ValueError( "At least one model must stay enabled." )

        connection.execute( queries.update_model, values )

        if is_default:
            connection.execute( sqlite_queries.InferenceEndpoints.set_default_model, ( model_id, endpoint_id ) )
