import { JSONValue } from '@/lib/types'

export class HttpError extends Error {
  status: number
  statusText: string
  response: Response
  // The answer's JSON, undefined for another body, such as nginx's page while the backend restarts. See lib/errors.ts.
  data: unknown

  constructor(response: Response, data?: unknown, message?: string) {
    super(message || `HTTP Error: ${response.status} ${response.statusText}`)
    this.name = 'HttpError'
    this.status = response.status
    this.statusText = response.statusText
    this.response = response
    this.data = data
  }
}

export interface FormDataJson {
    [k: string]: FormDataEntryValue
}

export type ApiRequestInit<TData = JSONValue> = Omit<RequestInit, 'body'> & {
  body?: TData | FormData
}

export async function apiFetch<TReturn, TData = JSONValue>(endpoint: string, options: ApiRequestInit<TData> = {}): Promise<TReturn> {
  const { body, ...customOptions } = options

  const headers = {
    // the proxy refuses writes without it, see its route.ts
    'x-requested-with': 'fetch',
    ...(body === undefined || body instanceof FormData ? {} : { 'content-type': 'application/json' }),
    // server-side requests go straight to Django, the key tells it the site
    ...(typeof window !== 'undefined' || !process.env.FRONTEND_KEY ? {} : { 'x-frontend-key': process.env.FRONTEND_KEY }),
    ...customOptions.headers,
  }

  const config: RequestInit = {
    method: body ? 'POST' : 'GET',
    ...customOptions,
    headers,
    body: body !== undefined ? body instanceof FormData ? body : JSON.stringify(body) : null,
    credentials: 'include',
  }

  // Route requests through API proxy to correctly set CSRF header. API_SERVER is set on the server only, so in the
  // browser every request takes the relative path to the proxy, and on the server a request without a body goes
  // straight to Django. A request with a body always takes the relative path, so it works in the browser only.
  const baseURL = (body ? '' : (process.env.API_SERVER ?? '')) + '/api/v0/'
  const response = await fetch(baseURL + endpoint, config)

  if (!response.ok) {
    // read from a copy, so the response can still be read
    const data = await response.clone().json().catch(() => undefined)
    throw new HttpError(response, data)
  }

  if (response.status === 204)
    return undefined as TReturn

  return response.json() as Promise<TReturn>
}