import { ReactNode, SubmitEvent, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'

import { Toast } from '@base-ui/react/toast'
import { IconEyeDiscount } from '@tabler/icons-react'

import { ButtonLoading } from '@/components/loading'
import { Alert } from '@/components/ui/alert'
import { buttonClass } from '@/components/ui/button'
import { checkClass, checkInputClass, checkLabelClass, labelClass } from '@/components/ui/form'

import { errorMessage } from '@/lib/errors'
import { WATCH_PERIODS } from '@/lib/price-watches'
import { addPriceWatch, priceWatchKeys, prolongPriceWatch } from '@/lib/queries'
import { PriceWatchPeriod } from '@/lib/types'

interface PriceWatchFormProps {
  product: number
  watched?: boolean  // the period prolongs the watch of the product instead of starting one
  onDone: () => void
  children?: ReactNode  // under the periods
}

// The choice of how long to watch the product's price, in a dialog
export default function PriceWatchForm({ product, watched = false, onDone, children }: PriceWatchFormProps) {
  const [period, setPeriod] = useState<PriceWatchPeriod>('month')
  const queryClient = useQueryClient()
  const toastManager = Toast.useToastManager()

  const { mutate: save, isPending, error } = useMutation({
    mutationFn: () => watched ? prolongPriceWatch(product, period) : addPriceWatch(product, period),
    onSuccess: () => {
      onDone()
      toastManager.add({ description: watched ? 'Срок продлён' : 'Мы сообщим Вам, когда цена снизится' })
    },
    // Prolonging fails when the watch is gone, such as with an order made in another tab: the list shows what there is
    onSettled: () => queryClient.invalidateQueries({ queryKey: priceWatchKeys.all }),
    meta: { inlineError: true },
  })

  const handleSubmit = (e: SubmitEvent<HTMLFormElement>) => {
    e.preventDefault()
    save()
  }

  return (
    <form onSubmit={handleSubmit}>
      <div role="radiogroup" aria-labelledby="price-watch-period-label">
        <div className={labelClass} id="price-watch-period-label">{watched ? 'Продлить ещё на:' : 'Следить за ценой:'}</div>
        {WATCH_PERIODS.map(({ value, label }) => (
          <label key={value} className={`mb-2 ${checkClass()}`}>
            <input type="radio" name="period" className={checkInputClass()} value={value} checked={value === period} onChange={() => setPeriod(value)} />
            <span className={checkLabelClass}>{label}</span>
          </label>
        ))}
      </div>
      {children}
      {error && <Alert variant="danger" className="mt-4 text-sm">{errorMessage(error)}</Alert>}
      <button className={`${buttonClass({ block: true, shadow: true })} mt-6`} disabled={isPending}>
        <IconEyeDiscount size={18} stroke={1.5} className="me-2" />{watched ? 'Продлить' : 'Сообщить о снижении цены'}
        {isPending && <ButtonLoading />}
      </button>
    </form>
  )
}
