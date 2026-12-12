# HTTP File Toolbox

A custom Home Assistant integration that allows automations and scripts to send HTTP requests and work with local files.

## Features

* Supports `GET`, `POST`, `PUT`, `PATCH`, `DELETE`, `HEAD`, and `OPTIONS`
* Custom headers
* JSON and text request bodies
* Returns the HTTP response to a variable
* Automatic JSON parsing when the response content type is `application/json`
* Creates or overwrites files from automation data
* Reads files into a response variable as either plain text or parsed JSON
* Runs automations when an optional HTTP listener receives a request, and can return a response from an automation or script

## Installation

Copy `custom_components/http_file_toolbox` into your Home Assistant `custom_components` directory and restart Home Assistant. If you installed an earlier version using the uppercase folder name, replace that folder with the lowercase one. The integration domain and existing action names are unchanged.

Add **HTTP File Toolbox** in **Settings → Devices & services**. Set a port when adding the integration or under **Configure** afterward. Leave it blank to disable the HTTP listener. It listens on `127.0.0.1` by default. To accept requests from other devices, enter the Home Assistant host's LAN address or `0.0.0.0` to listen on all IPv4 interfaces. The listener uses plain HTTP by default. Enable HTTPS before sending tokens over an untrusted network.

### HTTPS with Let's Encrypt

Enable **Use Let's Encrypt certificates** in the integration settings and set the port. The default certificate directory is `/ssl`, which is used by the Home Assistant Let's Encrypt and Duck DNS add-ons with their default file names. For Certbot, set the directory to the mounted path for your certificate, such as `/etc/letsencrypt/live/example.com`. Home Assistant must be able to read both `fullchain.pem` and `privkey.pem`, including any symlink targets.

The integration loads existing certificates. Your add-on or Certbot handles issuance and renewal. On renewal, the integration checks the files within about a minute and uses the new certificate for new TLS connections without restarting the server. If the updated pair cannot be loaded, the listener keeps serving the last valid certificate. If the initial pair cannot be loaded, Home Assistant retries starting HTTPS. Connect using the domain covered by the certificate, for example `https://example.com:8090/api/v1/test`.

## Examples

### Send an HTTP request

```yaml
action:
  - service: http_file_toolbox.request
    data:
      method: POST
      url: https://example.com/api
      headers:
        Content-Type: application/json
        Authorization: Bearer token
      body:
        foo: bar
    response_variable: http_result
```

If the response has a JSON content type, the service returns parsed JSON in `http_result.body`.

You can also access:

* `http_result.status`
* `http_result.headers`
* `http_result.body`

### Create or update a file

```yaml
action:
  - service: http_file_toolbox.write_file
    data:
      file_path: /config/sa.json
      data:
        hello: world
```

If the file already exists, it will be overwritten. If it does not exist, it will be created.

### Read a file into a variable

Read a text file:

```yaml
action:
  - service: http_file_toolbox.read_file
    data:
      file_path: /config/message.txt
      format: txt
    response_variable: file_result
```

Read and parse a JSON file:

```yaml
action:
  - service: http_file_toolbox.read_file
    data:
      file_path: /config/sa.json
      format: json
    response_variable: file_result
```

The file content is available in `file_result.data`. The service also returns `file_result.path` and `file_result.format`.

### Receive an HTTP request and respond

In the automation editor, add the **HTTP request received** trigger and enter a path such as `/api/v1/test`. Choose an HTTP method such as `POST`, or leave it empty to accept any method. A request with a different method receives HTTP 405 with the allowed method in the `Allow` header. Each path can be assigned to one enabled trigger. Add **Send HTTP response** and set **Request UUID** to `{{ trigger.request_id }}`. A script can also send the response if the automation passes it the UUID.

```yaml
alias: HTTP test
mode: parallel
triggers:
  - trigger: http_file_toolbox.request_received
    options:
      path: /api/v1/test
      method: POST
      timeout: 10
      wait_for_response: true
actions:
  - action: http_file_toolbox.respond
    data:
      request_id: "{{ trigger.request_id }}"
      body:
        ok: true
        received: "{{ trigger.body }}"
```

On Home Assistant versions with the legacy trigger API, edit the automation in YAML and use `trigger: http_file_toolbox` with `path`, `method`, `timeout`, `wait_for_response`, and optional `token` directly under the trigger.

For a listener configured on port 8090, call it from the Home Assistant host with:

```sh
curl http://127.0.0.1:8090/api/v1/test -H 'Content-Type: application/json' -d '{"hello":"world"}'
```

The trigger exposes `request_id`, `path`, `method`, `headers`, `query` (a list of values per query parameter), and `body` (parsed JSON or text). The response action sends text for a string and JSON for other values.

With **Wait for a response** enabled, the listener returns HTTP 504 if the response action does not finish within the configured number of seconds. With it disabled, the listener immediately returns HTTP 202 and runs the automation in the background. An unregistered path returns HTTP 404.

### Capture path parameters

Set the trigger path to `/api/logs/trace/{{trace_id}}`. A request to `/api/logs/trace/123` sets `trigger.path_params.trace_id` to the string `"123"`. `trigger.path` contains the actual request path.

A parameter must occupy a whole path segment and match one non-empty segment. Names can include letters, digits, and underscores, and must start with a letter or underscore. Multiple segments can have distinct parameters. Exact paths take priority. For overlapping templates, the first differing literal segment takes priority over a parameter. Templates that differ only in parameter names cannot both be registered.

### Protect an endpoint with a token

Set **Bearer token** in the HTTP trigger, or set `token: !secret http_toolbox_token` in its YAML options. Use a separate token for this endpoint. A blank field allows requests without authentication.

```sh
curl http://127.0.0.1:8090/api/v1/test -H "Authorization: Bearer ${HTTP_TOOLBOX_TOKEN}" -H 'Content-Type: application/json' -d '{"hello":"world"}'
```

A missing or incorrect token returns HTTP 401. The authorization header for a protected endpoint is omitted from the trigger payload.

## Use Cases

* Trigger webhooks
* Control external devices
* Send notifications to third-party services
* Integrate with REST APIs
* Exchange data with custom applications
* Store and reuse file data in Home Assistant automations

## License

MIT License.
