'use client'

import { useState } from 'react'
import Link from 'next/link'

import { Dialog } from '@base-ui/react/dialog'
import { IconEyeDiscount } from '@tabler/icons-react'

import { Loading } from '@/components/loading'
import PriceWatchForm from '@/components/product/price-watch-form'
import { buttonClass } from '@/components/ui/button'
import { formTextClass } from '@/components/ui/form'
import { Modal, ModalBody, ModalHeader } from '@/components/ui/modal'
import LoginForm from '@/components/user/login-form'
import SignInTabs from '@/components/user/sign-in-tabs'

import { formatPhone } from '@/lib/format'
import usePriceWatches, { watchEnd } from '@/lib/price-watches'
import { useSession } from '@/lib/session'
import { Product, User } from '@/lib/types'

// «Хочу дешевле»: the backend tells the user by SMS and mail when the product gets cheaper. The dialog signs a visitor
// in first, then goes on to the choice of the period.
export default function ProductPriceWatch({ product }: { product: Product }) {
  const [show, setShow] = useState(false)
  // the dialog keeps the form it has saved while it closes, though the product is watched by then
  const [added, setAdded] = useState(false)
  const { user, status } = useSession()
  const { watches, isLoading } = usePriceWatches()
  const watch = watches?.find(watch => watch.product.id === product.id)

  const showModal = () => {
    setAdded(false)
    setShow(true)
  }

  const hideModal = () => {
    setShow(false)
  }

  return (
    <>
      <button type="button" className={`${buttonClass({ variant: watch ? 'accent' : 'secondary', size: 'sm', block: true })} mb-6`} onClick={showModal}>
        <IconEyeDiscount size={18} stroke={1.5} className="me-2" />Хочу дешевле
      </button>
      <Modal show={show} onHide={hideModal}>
        {status === 'unauthenticated' ? (
          <SignInTabs ctx="pricewatch">
            <p className="mb-4">Войдите или зарегистрируйтесь, и мы сообщим Вам, когда <b>{product.title}</b> подешевеет.</p>
          </SignInTabs>
        ) : (
          <>
            <ModalHeader>
              <Dialog.Title className="mb-0 text-h5">Хочу дешевле</Dialog.Title>
            </ModalHeader>
            <ModalBody>
              {status === 'loading' || isLoading ? (
                <Loading className="py-12 text-center" />
              ) : !(user as User).phone_verified ? (
                <>
                  {/* An account made at checkout: nobody has proven yet that its phone, which the SMS would go to, is theirs */}
                  <p className="mb-4">
                    Мы сообщим по СМС, когда <b>{product.title}</b> подешевеет. Подтвердите свой телефон: войдите с кодом
                    из СМС.
                  </p>
                  <LoginForm embedded="pricewatch" ctx="login" />
                </>
              ) : watch && !added ? (
                <>
                  <p className="mb-4">Вы следите за ценой <b>{product.title}</b> до {watchEnd(watch)}</p>
                  <PriceWatchForm product={product.id} watched onDone={hideModal}>
                    <Link className="mt-4 inline-block text-sm" href="/user/watches/">Все товары, за которыми Вы следите</Link>
                  </PriceWatchForm>
                </>
              ) : (
                <>
                  <Terms product={product} user={user as User} />
                  <PriceWatchForm product={product.id} onDone={() => {
                    setAdded(true)
                    hideModal()
                  }} />
                </>
              )}
            </ModalBody>
          </>
        )}
      </Modal>
    </>
  )
}

// What the user gets, and where: mail goes to a confirmed address only
function Terms({ product, user }: { product: Product, user: User }) {
  return (
    <div className="mb-4">
      <p className="mb-0">
        Когда <b>{product.title}</b> подешевеет, мы пришлём Вам СМС на номер{" "}
        <span className="whitespace-nowrap">{formatPhone(user.phone)}</span>
        {user.email && user.email_verified && <> и письмо на {user.email}</>}
      </p>
      {user.email && !user.email_verified && (
        <span className={formTextClass}>
          Чтобы получать и письма, подтвердите адрес {user.email} в <Link href="/user/profile/">профиле</Link>
        </span>
      )}
    </div>
  )
}
