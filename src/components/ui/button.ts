// Tailwind classes of a button, also for a link or a span that looks like one: Singer's look with the API of cartzilla's.
// Classes added next to these must not set what they set: display, padding, font size, border and colors.

const base = 'items-center border no-underline select-none transition-colors hover:no-underline focus-visible:outline-none focus-visible:ring-4 focus-visible:ring-primary/25 disabled:pointer-events-none disabled:opacity-65'

const variants = {
  'primary': 'border-primary bg-primary text-white hover:border-primary-hover hover:bg-primary-hover',
  'outline-primary': 'border-primary text-primary hover:bg-primary hover:text-white',
  'warning': 'border-warning bg-warning text-white hover:border-warning-hover hover:bg-warning-hover',
  'success': 'border-success bg-success text-white hover:border-success-hover hover:bg-success-hover',
  'danger': 'border-danger bg-danger text-white hover:border-danger-hover hover:bg-danger-hover',
  'outline-success': 'border-success text-success hover:bg-success hover:text-white',
  // in an Alert, in its ink (ui/alert.tsx): the retry button of LoadError
  'outline-alert': 'border-(--alert-ink) text-(--alert-ink) hover:bg-(--alert-ink) hover:text-white',
  'link': 'border-transparent text-primary hover:text-primary-hover',
  'link-danger': 'border-transparent text-danger hover:underline',
  // the product's pages on the Wildberries and Ozon marketplaces
  'wb': 'border-wb bg-wb text-white hover:border-wb-hover hover:bg-wb-hover',
  'ozon': 'border-ozon bg-ozon text-white hover:border-ozon-hover hover:bg-ozon-hover',
}

const sizes = {
  xs: 'rounded px-2 py-1 text-2xs',
  sm: 'rounded px-2 py-1 text-xs',
  md: 'rounded-md px-3 py-1.5',
  lg: 'rounded-lg px-4 py-2 text-lg',
  'icon-sm': 'rounded px-1.5 py-[calc(.25rem-1px)] text-sm', // an icon only button in a table row, see rowIconClass
  flush: 'rounded-md px-0 py-1.5', // a link button without side padding
}

// The icon of an icon-sm button. That button is laid out as the status badges in its row are (badgeClass with size 'sm'):
// a line of text-sm without leading on the baseline, with their padding less its border, so that it is as high as they
// are and level with them in any font and font size. The icon is in that line, over its padding as much as it is higher.
export const rowIconClass = 'inline-block size-4 -my-[calc((1rem-1em)/2)] align-top'

export type ButtonVariant = keyof typeof variants
export type ButtonSize = keyof typeof sizes

// A block button takes the full width; `start` puts its content at the start instead of the middle.
// `shadow` is cartzilla's glow, Singer's buttons have none.
export function buttonClass({ variant = 'primary', size = 'md', block = false, start = false }: {
  variant?: ButtonVariant,
  size?: ButtonSize,
  block?: boolean,
  shadow?: boolean,
  start?: boolean,
} = {}) {
  const layout = size === 'icon-sm' ? 'inline-block align-baseline leading-none' : `${block ? 'flex w-full' : 'inline-flex'} align-middle leading-tight`
  return `${layout} ${start ? 'justify-start text-start' : 'justify-center text-center'} ${base} ${variants[variant]} ${sizes[size]}`
}
