import { ReactNode } from 'react'
import { IconAlertCircle, IconAlertTriangle, IconCircleCheck, IconInfoCircle } from '@tabler/icons-react'

// The theme's message boxes, cartzilla's in its colors and square: the variant's color, and the icon of an alert given
// none. The theme has no success color, Bootstrap's is used; the accent is the theme's red.
const variants = {
  success: { color: '[--alert-color:#28a745]', Icon: IconCircleCheck },
  danger: { color: '[--alert-color:var(--color-danger)]', Icon: IconAlertTriangle },
  info: { color: '[--alert-color:var(--color-info)]', Icon: IconInfoCircle },
  accent: { color: '[--alert-color:var(--color-primary)]', Icon: IconInfoCircle },
  warning: { color: '[--alert-color:var(--color-warning)]', Icon: IconAlertCircle },
  secondary: { color: '[--alert-color:var(--color-gray-600)]', Icon: IconInfoCircle },
}

// A message box without a border: a faint tint of the variant's color, the text in the body color, and the icon in
// a round chip of a stronger tint. The ink, the color darkened, is that of the icon, the links and the outline-alert
// buttons inside (ui/button.ts). The icon follows the font size.
export function Alert({ variant, icon, className = '', children }: {
  variant: keyof typeof variants,
  icon?: ReactNode,
  className?: string,
  children: ReactNode
}) {
  const { color, Icon } = variants[variant]
  return (
    <div className={`flex items-start gap-3.5 bg-[color-mix(in_oklab,var(--alert-color)_8%,white)] px-5 py-4 leading-normal text-body [--alert-ink:color-mix(in_oklab,var(--alert-color)_80%,black)] [&_a]:text-(--alert-ink) [&_a]:underline [&_a]:underline-offset-[.2em] [&_a]:hover:no-underline ${color} ${className}`} role="alert">
      <div className="-my-[.25em] grid size-[2em] flex-none place-items-center rounded-full bg-[color-mix(in_oklab,var(--alert-color)_20%,white)] text-(--alert-ink) [&_svg]:size-[1.1em]">
        {icon ?? <Icon size={18} stroke={1.5} />}
      </div>
      <div className="min-w-0">{children}</div>
    </div>
  )
}
