"""The page for trying the API in a browser.

FastAPI's built-in page loads whatever version of Swagger UI is newest. Any script on this
page can read the user's data, so this one loads a fixed version, and the browser checks
that the files have not been altered.
"""

_SWAGGER = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.36.0"

# This page is the only one allowed to load anything from the internet.
DOCS_POLICY = (
    "default-src 'none'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; "
    "frame-ancestors 'none'; style-src 'unsafe-inline' https://cdn.jsdelivr.net; "
    "script-src 'unsafe-inline' https://cdn.jsdelivr.net"
)

DOCS_PAGE = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>TFSA Contribution Room Tracker API</title>
<link rel="stylesheet" href="{_SWAGGER}/swagger-ui.css" crossorigin="anonymous"
  integrity="sha256-frn1oSXkvJs/C3GGm2bRo9fFAfly9T1E75HCrmxb2l4=">
</head>
<body>
<div id="docs">Loading. This page needs an internet connection; the API does not.</div>
<script src="{_SWAGGER}/swagger-ui-bundle.js" crossorigin="anonymous"
  integrity="sha256-sWTFoiU15A2uCMACcWdKZ+Q37BlQmMVfzt+P+sesPIg="></script>
<script>SwaggerUIBundle({{url: "/openapi.json", dom_id: "#docs", validatorUrl: null}});</script>
</body>
</html>
"""
