import { HttpError } from '@/lib/queries/fetch'

// The backend's error messages are meant for the customer and are shown as they come (django-shop's
// sewingworld/api/exceptions.py replaces the DRF defaults that reach the storefront). The texts here are for what
// the backend didn't answer: the request didn't reach it, or something else answered, such as nginx while it restarts.

// Messages by field, as the backend sends them for a form; a detail and messages of the whole form are in
// non_field_errors
export type FieldErrors = Record<string, string[]>

export const NETWORK_ERROR = 'Нет связи с сайтом, проверьте подключение к интернету и попробуйте ещё раз'
export const UNAVAILABLE = 'Сайт временно недоступен, попробуйте ещё раз через несколько минут'
export const SOMETHING_WRONG = 'Что-то пошло не так, попробуйте ещё раз'

const isStrings = (value: unknown): value is string[] =>
  Array.isArray(value) && value.length > 0 && value.every((item) => typeof item === 'string')

// Whether a failed request may succeed when it is sent again: no answer, an error of the server or nginx, a timeout or
// too many requests. The backend answers any other 4xx (not found, not allowed, a bad request) the same way again.
export function isTransient(error: unknown) {
  return !(error instanceof HttpError) || error.status >= 500 || error.status === 408 || error.status === 429
}

// The messages of the backend's answer: {"field": ["…"]}, {"detail": "…"} or a list of messages. Anything else, such as
// the proxy's own {"error": "…"}, carries none.
export function fieldErrors(error: unknown): FieldErrors {
  if (!(error instanceof HttpError))
    return {}
  const { data } = error
  if (isStrings(data))
    return { non_field_errors: data }
  if (data === null || typeof data !== 'object')
    return {}
  const errors: FieldErrors = {}
  for (const [field, value] of Object.entries(data)) {
    if (field === 'detail' && typeof value === 'string')
      errors.non_field_errors = [...(errors.non_field_errors ?? []), value]
    else if (isStrings(value))
      errors[field] = [...(errors[field] ?? []), ...value]
  }
  return errors
}

// One message telling the customer why the request failed: the backend's first message, the form's own before those
// of its fields, or what happened to the request when the backend gave none
export function errorMessage(error: unknown): string {
  const { non_field_errors: formErrors, ...fields } = fieldErrors(error)
  const message = formErrors?.[0] ?? Object.values(fields)[0]?.[0]
  if (message !== undefined)
    return message
  if (error instanceof TypeError) // fetch() fails with it when there is no connection
    return NETWORK_ERROR
  if (error instanceof HttpError && error.status >= 500)
    return UNAVAILABLE
  return SOMETHING_WRONG
}

// The messages a form shows above its button, as no control of it shows them: those of the whole form or of fields it
// doesn't have, or the one telling what happened when the backend gave none
export function formErrors(error: unknown, fields: readonly string[]): string[] {
  if (!error)
    return []
  const errors = fieldErrors(error)
  if (Object.keys(errors).length === 0)
    return [errorMessage(error)]
  return Object.entries(errors).filter(([field]) => !fields.includes(field)).flatMap(([, messages]) => messages)
}
