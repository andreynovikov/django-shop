'use client'

import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'

import { Dialog } from '@base-ui/react/dialog'
import { IconClockPlus, IconTrash } from '@tabler/icons-react'

import { LoadError } from '@/components/load-error'
import { ButtonLoading, PageLoading } from '@/components/loading'
import NoImage from '@/components/product/no-image'
import ProductPrice from '@/components/product/price'
import PriceWatchForm from '@/components/product/price-watch-form'
import ProductLink from '@/components/product/product-link'
import SizedImage from '@/components/product/sized-image'
import { buttonClass } from '@/components/ui/button'
import { Modal, ModalBody, ModalHeader } from '@/components/ui/modal'
import UserTopbar from '@/components/user/topbar'

import usePriceWatches, { watchEnd } from '@/lib/price-watches'
import { productImageAlt } from '@/lib/product-image'
import { priceWatchKeys, removePriceWatch } from '@/lib/queries'
import { PriceWatch } from '@/lib/types'

// The products whose price the user watches, «Хочу дешевле» on their pages. The sidebar sends a visitor to the login page.
export default function UserPriceWatches() {
  const { watches, error, refetch } = usePriceWatches()

  // the watch that the dialog prolongs, it stays while the dialog closes, which `prolonging` starts
  const [prolonged, setProlonged] = useState<PriceWatch>()
  const [prolonging, setProlonging] = useState(false)

  return (
    <>
      <UserTopbar>
        <div className="me-4 flex w-full text-center text-overlap">&nbsp;</div>
      </UserTopbar>
      {watches === undefined ? (
        error ? <LoadError error={error} retry={() => refetch()} /> : <PageLoading />
      ) : watches.length > 0 ? watches.map((watch, index) => (
        <PriceWatchRow key={watch.product.id} watch={watch} last={index === watches.length - 1} onProlong={() => {
          setProlonged(watch)
          setProlonging(true)
        }} />
      )) : (
        <>
          <p className="mb-4 text-xl font-light">Здесь появятся товары, за ценой которых Вы следите</p>
          <p className="mb-4 text-muted">Нажмите «Хочу дешевле» на странице товара, и мы сообщим Вам, когда он подешевеет.</p>
        </>
      )}
      <Modal show={prolonging} onHide={() => setProlonging(false)}>
        {prolonged && (
          <>
            <ModalHeader>
              <Dialog.Title className="mb-0 text-h5">{prolonged.product.title}</Dialog.Title>
            </ModalHeader>
            <ModalBody>
              <p className="mb-4">Вы следите за ценой до {watchEnd(prolonged)}</p>
              <PriceWatchForm product={prolonged.product.id} watched onDone={() => setProlonging(false)} />
            </ModalBody>
          </>
        )}
      </Modal>
    </>
  )
}

function PriceWatchRow({ watch, last, onProlong }: { watch: PriceWatch, last: boolean, onProlong: () => void }) {
  const { product } = watch
  const queryClient = useQueryClient()

  const { mutate: remove, isPending } = useMutation({
    mutationFn: () => removePriceWatch(product.id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: priceWatchKeys.all }),
    meta: { errorTitle: 'Товар не удалён' },
  })

  return (
    <div className={`mb-6 pb-4 sm:flex sm:justify-between sm:pb-2 ${last ? '' : 'border-b'}`}>
      <div className="block text-center sm:flex sm:items-start sm:text-start">
        <ProductLink className="mx-auto block w-40 shrink-0 sm:me-6" code={product.code}>
          {product.image ? (
            <span className="relative block size-40">
              <SizedImage image={product.image} sizes="160px" alt={productImageAlt(product)} />
            </span>
          ) : (
            <NoImage size={160} />
          )}
        </ProductLink>
        <div className="pt-2">
          <h3 className="mb-2 text-base leading-[1.2] font-medium">
            <ProductLink className="text-heading hover:text-primary" code={product.code}>{product.title}</ProductLink>
          </h3>
          {(product.whatis || product.partnumber) && <div className="text-sm text-muted">{product.whatis} {product.partnumber}</div>}
          <div className="pt-2 text-lg text-accent"><ProductPrice product={product} /></div>
          <div className="pt-2 text-sm">
            Сообщим о цене ниже <span className="whitespace-nowrap">{watch.cost.toLocaleString('ru')} руб</span>
            <span className="block text-muted">до {watchEnd(watch)}</span>
          </div>
        </div>
      </div>
      <div className="mx-auto pt-2 text-center whitespace-nowrap sm:mx-0 sm:ps-4">
        <button className={`${buttonClass({ variant: 'outline-primary', size: 'sm' })} me-2`} type="button" onClick={onProlong}>
          <IconClockPlus size={14} stroke={1.5} className="me-2" />Продлить
        </button>
        <button className={buttonClass({ variant: 'outline-danger', size: 'sm' })} type="button" onClick={() => remove()} disabled={isPending}>
          <IconTrash size={14} stroke={1.5} className="me-2" />Удалить
          {isPending && <ButtonLoading />}
        </button>
      </div>
    </div>
  )
}
