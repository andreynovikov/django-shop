"""HTTP mocks backed by local OpenAPI snapshots of the marketplaces and carriers."""
import json
from collections import deque
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from openapi_schema_validator import OAS30ReadValidator, OAS30WriteValidator


def load_spec(path):
    return json.loads((Path(__file__).parent / 'data' / path).read_text(encoding='utf-8'))


def resolve(spec, definition):
    if '$ref' not in definition:
        return definition
    ref = definition['$ref']
    if not ref.startswith('#/'):
        raise ValueError(f'Expected a local reference, got {ref!r}')
    target = spec
    for part in ref[2:].split('/'):
        target = target[part.replace('~1', '/').replace('~0', '~')]
    return resolve(spec, target)


def validate_json(spec, validator_class, definition, payload):
    content = resolve(spec, definition)['content']
    schema = next(value['schema'] for media_type, value in content.items()
                  if media_type == 'application/json' or media_type.endswith('+json'))
    validate_schema(spec, validator_class, schema, payload)


def validate_schema(spec, validator_class, schema, value):
    validator = validator_class(spec, format_checker=validator_class.FORMAT_CHECKER)
    validator.evolve(schema=schema).validate(value)


def query_parameters(spec, operation):
    parameters = (resolve(spec, parameter) for parameter in operation.get('parameters', []))
    return {parameter['name']: parameter for parameter in parameters if parameter['in'] == 'query'}


class OpenAPIMock:
    """
    Check the actual wire request and validate each JSON response before serving it.

    It stands in for urlopen: each call must be the next request queued with expect(), and a request left unmade
    fails the test. Requests and responses are validated against the operation in the bundled schema. The headers
    given to the mock are checked on every request, unless expect() gives others; a header of value None must be
    absent.
    """

    def __init__(self, test, headers):
        self.test = test
        self.headers = headers
        self.pending = deque()
        self.test.addCleanup(self.assert_consumed)

    def assert_consumed(self):
        self.test.assertEqual([call[2] for call in self.pending], [], 'Expected API requests were not made')

    def expect(self, spec, path, method, response, *, body=None, form=None, query=None, status=200, path_params=None,
               headers=None):
        """
        Queues the request and the response to it. body is the expected JSON body; form the fields of a form body,
        which carries the operation's query parameters, as CDEK's token request does. A response in bytes is served
        as it is, even with a status the operation doesn't document.
        """
        path_item = spec['paths'][path]
        operation = path_item[method.lower()]
        servers = operation.get('servers') or path_item.get('servers') or spec['servers']
        server = servers[0]['url']
        if server.startswith('//'):
            server = 'https:' + server
        url = server.rstrip('/') + path.format(**(path_params or {}))
        self.pending.append((spec, operation, url, method, response, body, form, query or {}, status,
                             {**self.headers, **(headers or {})}))

    def __call__(self, request, **kwargs):
        self.test.assertTrue(self.pending, f'Unexpected request to {request.full_url}')
        spec, operation, url, method, response, body, form, query, status, headers = self.pending.popleft()
        actual_url = urlsplit(request.full_url)
        self.test.assertEqual((request.get_method(), actual_url._replace(query='').geturl()), (method, url))
        self.test.assertEqual(parse_qs(actual_url.query), query)
        # urllib.request.Request keeps header names as str.capitalize() makes them, such as Api-key
        for name, value in headers.items():
            self.test.assertEqual(request.get_header(name.capitalize()), value)
        if 'timeout' in kwargs:
            self.test.assertGreater(kwargs['timeout'], 0)

        if form is not None:
            self.test.assertEqual(request.get_header('Content-type'), 'application/x-www-form-urlencoded')
            fields = parse_qs(request.data.decode(), keep_blank_values=True)
            self.test.assertEqual(fields, {name: [value] for name, value in form.items()})
            parameters = query_parameters(spec, operation)
            self.test.assertLessEqual({name for name, parameter in parameters.items() if parameter.get('required')}, set(fields))
            for name, [value] in fields.items():
                validate_schema(spec, OAS30WriteValidator, parameters[name]['schema'], value)
        elif body is None:
            self.test.assertIsNone(request.data)
        else:
            self.test.assertEqual(request.get_header('Content-type').split(';', 1)[0].strip(), 'application/json')
            actual = json.loads(request.data)
            validate_json(spec, OAS30WriteValidator, operation['requestBody'], actual)
            self.test.assertEqual(actual, body)

        if isinstance(response, bytes):  # An intentionally malformed or undocumented response.
            encoded = response
        elif 'content' in (definition := resolve(spec, operation['responses'][str(status)])):
            validate_json(spec, OAS30ReadValidator, definition, response)
            encoded = json.dumps(response).encode()
        else:
            self.test.assertIsNone(response)
            encoded = b''

        stream = BytesIO(encoded)
        if status >= 400:
            raise HTTPError(request.full_url, status, 'Marketplace error', {}, stream)
        return stream
