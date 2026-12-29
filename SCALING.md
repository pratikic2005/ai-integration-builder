# Multi-Vendor Scaling Guide

## Overview

The Integration Builder is now designed to support multiple API vendors through a configuration-based approach. Adding support for a new vendor requires creating configuration files, not modifying code.

## Architecture

### Vendor Detection Flow

```
User pastes URL
    ↓
System checks URL against all vendor profiles
    ↓
Matches allowed_doc_hosts → Vendor detected
    ↓
Loads vendor profile and documentation
    ↓
Generates connector using vendor-specific rules
```

### File Structure

```
vendors/
├── calendly.json      # Fully implemented
├── slack.json         # Profile ready
├── github.json        # Profile ready
├── stripe.json        # Profile ready
└── <your-vendor>.json

sources/
├── calendly/
│   ├── snapshot.json  # Captured docs with provenance
│   └── pages/         # Raw .md files
└── <your-vendor>/
    └── (created by: python -m builder.sources <vendor>)

fixtures/
├── calendly/
│   └── synthetic_org.json
└── <your-vendor>/
    └── synthetic_data.json

examples/
├── calendly_example_spec.json
└── <your-vendor>_example_spec.json
```

## Adding a New Vendor

### Step 1: Create Vendor Profile

Create `vendors/<vendor>.json`:

```json
{
  "vendor": "example",
  "display_name": "Example API",
  "supplied_source": "https://docs.example.com/api",
  "allowed_doc_hosts": ["docs.example.com", "api.example.com"],
  "api_base_url": "https://api.example.com",
  "secret_ref": "EXAMPLE_API_KEY",
  "auth_style": "bearer",
  "pages": [
    {"key": "users", "url": "https://docs.example.com/api/users"},
    {"key": "pagination", "url": "https://docs.example.com/api/pagination"},
    {"key": "rate_limits", "url": "https://docs.example.com/api/rate-limits"},
    {"key": "auth", "url": "https://docs.example.com/api/authentication"}
  ],
  "approved_read_endpoints": [
    "GET /users",
    "GET /organizations"
  ],
  "endpoint_scopes": {
    "GET /users": "users:read",
    "GET /organizations": "orgs:read"
  },
  "pagination_style": "cursor",
  "denied_fields": ["email", "phone"],
  "denied_query_params": ["email"],
  "context_values": {
    "org_id": "Organization ID"
  },
  "notes": "Example API profile"
}
```

### Step 2: Capture Documentation

Run the documentation fetcher:

```bash
python -m builder.sources example
```

This will:
1. Fetch all pages listed in the vendor profile
2. Validate they come from allowed hosts
3. Chunk the Markdown by headings
4. Save to `sources/example/snapshot.json`
5. Store raw pages in `sources/example/pages/`

### Step 3: Create Test Fixtures

Create `fixtures/example/synthetic_example.json`:

```json
{
  "org_id": "org_12345",
  "users": [
    {
      "id": "user_001",
      "name": "Test User 1",
      "created_at": "2024-01-01T00:00:00Z"
    }
  ],
  "api_responses": {
    "/users": {
      "data": "...",
      "pagination": {
        "next_cursor": "cursor123"
      }
    }
  }
}
```

### Step 4: (Optional) Create Example Spec

Create `examples/example_example_spec.json` with a hand-written connector spec for testing without calling the AI model.

### Step 5: Test

1. Start the app: `python -m app.server`
2. Paste a documentation URL from your vendor
3. The UI should detect the vendor automatically
4. Click "Load documentation"
5. Choose datasets and generate

## Vendor Profile Reference

### Required Fields

| Field | Type | Description |
|-------|------|-------------|
| `vendor` | string | Short lowercase identifier (a-z0-9_) |
| `display_name` | string | Human-readable name shown in UI |
| `allowed_doc_hosts` | array | Allowed documentation domains (security allowlist) |
| `api_base_url` | string | Base URL for API requests |
| `secret_ref` | string | Environment variable name for credentials |
| `pages` | array | List of documentation pages to fetch |

### Optional Fields

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `supplied_source` | string | - | Original docs link provided by user |
| `auth_style` | string | `"bearer"` | Authentication method |
| `pagination_style` | string | `"cursor"` | Pagination approach |
| `approved_read_endpoints` | array | `[]` | Allowlist of safe read endpoints |
| `endpoint_scopes` | object | `{}` | Required OAuth scopes per endpoint |
| `denied_fields` | array | `[]` | Fields to never request (PII, sensitive data) |
| `denied_query_params` | array | `[]` | Query params to never use |
| `context_values` | object | `{}` | Values needed for API context |
| `notes` | string | - | Internal documentation |

## Supported Authentication Styles

Currently implemented:
- **bearer**: `Authorization: Bearer <token>` (Calendly, Slack, Stripe)

Future support needed:
- **oauth2**: OAuth 2.0 client credentials or authorization code
- **api_key_header**: Custom header with API key
- **api_key_query**: API key in query string
- **signature**: HMAC or other signature-based auth

## Supported Pagination Styles

Currently implemented:
- **cursor**: Token-based pagination (next_page_token, cursor)

Future support needed:
- **offset**: Offset/limit pagination
- **link_header**: RFC 8288 Link headers (GitHub style)
- **page_number**: Page number pagination

## URL Detection Logic

The system auto-detects vendors by matching the hostname of the pasted URL against `allowed_doc_hosts` in all vendor profiles:

1. User pastes `https://docs.slack.dev/apis/web-api/pagination/`
2. System extracts hostname: `docs.slack.dev`
3. Checks all `vendors/*.json` files
4. Finds `slack.json` with `"allowed_doc_hosts": ["api.slack.com", "docs.slack.dev"]`
5. Loads Slack vendor profile
6. Shows "✓ Detected vendor: Slack" in UI

## Security Considerations

### Documentation Allowlist

The `allowed_doc_hosts` field acts as a security boundary:

- Only HTTPS URLs are accepted
- Only hosts explicitly listed can be fetched
- No credentials or non-standard ports allowed
- Each redirect hop is re-validated against the allowlist

### Endpoint Approval

The `approved_read_endpoints` field prevents the AI model from generating calls to:
- Write/modify endpoints (POST, PUT, DELETE)
- Admin-only endpoints
- Endpoints that return sensitive data

### Field Denial

The `denied_fields` array blocks access to:
- PII (email, phone, address)
- Sensitive data (passwords, tokens, credit cards)
- Internal metadata (IP addresses, user agents)

## Vendor Contribution Workflow

To contribute a new vendor profile:

1. Fork the repository
2. Create vendor profile following the template
3. Run documentation capture
4. Create synthetic fixtures
5. Test the full flow (load docs → generate → test)
6. Submit PR with:
   - `vendors/<vendor>.json`
   - `sources/<vendor>/snapshot.json`
   - `fixtures/<vendor>/synthetic_data.json`
   - Updated `SCALING.md` vendor list

## Troubleshooting

### "This documentation URL is not from a supported official source"

**Cause**: The URL's hostname is not in any vendor's `allowed_doc_hosts`

**Fix**: Add the hostname to the appropriate vendor profile, or create a new vendor profile

### "Expected Markdown but received HTML"

**Cause**: The URL returns HTML instead of Markdown

**Fix**: Find the `.md` variant of the page (many doc sites serve both)

### "HTTP 403 fetching documentation"

**Cause**: The documentation site blocks automated requests

**Fix**: Check if the site requires authentication or has rate limits

### Vendor detected but no snapshot

**Cause**: The vendor profile exists but `python -m builder.sources <vendor>` hasn't been run

**Fix**: Run the documentation capture script

## Extending Templates

If a new vendor needs an authentication or pagination pattern that isn't implemented:

1. Add the new pattern to `builder/templates/connector_v1.py.tmpl`
2. Update `builder/render.py` to route to the new pattern
3. Add tests in `tests/test_render.py`
4. Document the new pattern in this guide

Example: Adding OAuth 2.0 support

```python
# In connector_v1.py.tmpl
{% if auth_style == "oauth2" %}
class OAuthAuthenticator:
    def __init__(self, client_id: str, client_secret: str):
        self.client_id = client_id
        self.client_secret = client_secret
        self.access_token: str | None = None
    
    def get_token(self) -> str:
        # Token acquisition logic
        ...
{% endif %}
```

## Roadmap

### Phase 1: Core Scaling (Complete)
- ✅ Multi-vendor profile support
- ✅ URL-to-vendor auto-detection  
- ✅ Vendor list API endpoint
- ✅ UI vendor picker with detection

### Phase 2: Documentation Discovery
- ⏳ llms.txt-based page discovery
- ⏳ Sitemap.xml crawling
- ⏳ OpenAPI spec ingestion

### Phase 3: Template Extensions
- ⏳ OAuth 2.0 authentication
- ⏳ Offset/limit pagination
- ⏳ Link header pagination
- ⏳ API key authentication

### Phase 4: Vendor Marketplace
- ⏳ Community vendor profiles
- ⏳ Vendor verification badges
- ⏳ Usage statistics and popularity
- ⏳ One-click vendor addition

## Examples

### Real Vendor: Slack

Slack is configured with:
- Docs hosts: `api.slack.com`, `docs.slack.dev`
- Cursor pagination
- Bearer token auth
- Required scopes: `users:read`, `channels:read`, etc.

Paste any of these URLs to load Slack docs:
- `https://api.slack.com/methods/users.list`
- `https://docs.slack.dev/apis/web-api/pagination/`
- `https://api.slack.com/docs/rate-limits`

### Real Vendor: GitHub

GitHub is configured with:
- Docs host: `docs.github.com`
- Link header pagination (RFC 8288)
- Bearer token auth
- Org-based endpoints

Paste any GitHub REST API documentation URL.

### Real Vendor: Stripe

Stripe is configured with:
- Docs hosts: `stripe.com`, `docs.stripe.com`
- Cursor pagination (`starting_after`)
- Bearer token auth (secret key)
- Strong PII denial rules

Paste any Stripe API documentation URL.

## Support

For questions or issues:
1. Check this guide and README.md
2. Review existing vendor profiles for examples
3. Run tests: `python -m unittest`
4. Open an issue with:
   - Vendor name
   - Documentation URL attempted
   - Error message received
   - Contents of `vendors/<vendor>.json`

