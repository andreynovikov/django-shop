import { MouseEvent } from 'react'
import { useQuery } from '@tanstack/react-query'

import { loadOrderReceipt, orderKeys } from '@/lib/queries'
import { Order } from '@/lib/types'

import { IconReceipt } from '@tabler/icons-react'

import { buttonClass, rowIconClass } from '@/components/ui/button'
import Tooltip from '@/components/ui/tooltip'

const label = 'Кассовый чек'

// The receipt of a paid order at the fiscal data operator's site: a button with the text, or an icon in a table row
export default function OrderReceiptLink({ url, iconOnly = false }: { url: string, iconOnly?: boolean }) {
  // the list's rows open the order when clicked
  const handleClick = (event: MouseEvent<HTMLAnchorElement>) => event.stopPropagation()

  const link = (
    <a
      href={url}
      target="_blank"
      rel="noopener noreferrer"
      className={buttonClass({ variant: 'success', size: iconOnly ? 'icon-sm' : 'sm' })}
      onClick={handleClick}
      aria-label={iconOnly ? label : undefined}>
      <IconReceipt size={iconOnly ? 16 : 18} className={iconOnly ? rowIconClass : 'size-4.5'} stroke={1.5} />
      {!iconOnly && <span className="ms-2">Посмотреть кассовый чек</span>}
    </a>
  )

  if (!iconOnly)
    return link

  return (
    <Tooltip content={label}>
      {link}
    </Tooltip>
  )
}

// The order page's item with the receipt. A paid order whose receipt_url is not there yet asks for it: Django looks it
// up at YooKassa, whose receipt may still be on its way to the operator.
export function OrderReceiptItem({ order }: { order: Order }) {
  const { data } = useQuery({
    queryKey: orderKeys.receipt(order.id),
    queryFn: () => loadOrderReceipt(order.id),
    enabled: order.paid && !order.receipt_url,
  })

  const url = order.receipt_url || data?.url
  if (!url)
    return null

  return (
    <li className="pt-2">
      <OrderReceiptLink url={url} />
    </li>
  )
}
