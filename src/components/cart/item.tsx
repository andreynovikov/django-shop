import { KeyboardEventHandler, useState, useEffect, FocusEventHandler } from 'react'

import { IconCircleX } from '@tabler/icons-react'

import { badgeClass } from '@/components/ui/badge'
import { buttonClass } from '@/components/ui/button'
import { formTextClass, inputClass, labelClass } from '@/components/ui/form'
import NoImage from '@/components/product/no-image'
import SizedImage from '@/components/product/sized-image'
import ProductLink from '@/components/product/product-link'

import { useDebounce } from '@/lib/debounce'
import { BasketGift, BasketItem, BasketItemProduct } from '@/lib/types'
import { productImageAlt } from '@/lib/product-image'

// The quantity typed, in whole packs up to 10000, or the current one when nothing is typed
function getUpdatedQuantity(value: string, quantity: number, pack: number) {
  if (!value || isNaN(+value))
    return quantity
  return Math.min(Math.ceil(Math.max(1, +value) / pack), Math.floor(10000 / pack)) * pack
}

// Below the item's own controls, as the gift has none: it comes and goes with the item, in the item's quantity. On a phone,
// where the item is a centered column, a frame tells it from the next one; wider, it lines up with the item's title.
function CartGift({ gift: { product, quantity } }: { gift: BasketGift }) {
  return (
    <div className="mx-auto mt-4 flex max-w-xs items-center rounded-lg border p-3 text-start sm:mx-0 sm:mt-0 sm:max-w-none sm:border-0 sm:p-0 sm:ps-46">
      <ProductLink className="relative block size-16 shrink-0" code={product.code}>
        {product.image ? (
          <SizedImage image={product.image} sizes="64px" alt={productImageAlt(product)} />
        ) : (
          <NoImage size={64} />
        )}
      </ProductLink>
      <div className="ps-3 text-sm">
        <div><span className={`${badgeClass()} bg-success text-white`}>Подарок</span></div>
        <ProductLink className="text-heading hover:text-primary" code={product.code}>
          {product.title}
        </ProductLink>
        <div>
          <del className="me-2 text-muted">{product.price.toLocaleString('ru')}<small>&nbsp;руб</small></del>
          <span className="me-2 text-accent">0<small>&nbsp;руб</small></span>
          <span className="text-muted">x {quantity}</span>
        </div>
      </div>
    </div>
  )
}

interface CartItemProps {
  item: BasketItem
  first: boolean
  last: boolean
  removeItem: (product: BasketItemProduct) => void
  setQuantity: (product: BasketItemProduct, quantity: number, onError?: () => void) => void
  isChanging: boolean  // a change from the cart is on its way to the basket, until the basket is loaded again
}

// The basket gets the typed quantity after a pause in typing, or right away when the field loses focus,
// e.g. to a click on the order button: basket changes run one at a time, and the order waits for it
export default function CartItem({ item, first, last, removeItem, setQuantity, isChanging }: CartItemProps) {
  // the backend tells it: a wholesale site sells the products sold in packs only in whole packs
  const pack = item.product.pack ?? 1
  const [inputValue, setInputValue] = useState(String(item.quantity))
  const [isEditing, setIsEditing] = useState(false)
  const debouncedInput = useDebounce(inputValue, 500)
  // Out of the field it shows the quantity the basket gets, in whole packs, also when the basket's quantity
  // isn't, e.g. after the product began to be sold in packs: the effect below then sends it.
  const fieldValue = isEditing ? inputValue : String(getUpdatedQuantity(inputValue, item.quantity, pack))
  // A failed change shows the basket's quantity again, so it isn't sent again after the next pause (the toast tells why)
  const showBasketQuantity = () => setInputValue(String(item.quantity))

  const handleKeyDown: KeyboardEventHandler<HTMLInputElement> = (e) => {
    if (e.key === 'Enter') {
      e.preventDefault()
      e.currentTarget.blur()
    }
  }

  const handleFocus: FocusEventHandler<HTMLInputElement> = () => {
    setIsEditing(true)
    setInputValue(fieldValue)
  }

  const handleBlur: FocusEventHandler<HTMLInputElement> = () => {
    setIsEditing(false)
    const quantity = getUpdatedQuantity(inputValue, item.quantity, pack)
    setQuantity(item.product, quantity, showBasketQuantity)
    if (String(quantity) !== inputValue)
      setInputValue(String(quantity))
  }

  // After a pause in typing. It skips a value the field has moved on from, waits for the change on its way
  // and runs again when that is done, with the basket up to date, so the same quantity isn't sent twice.
  // It sends once the render is done: a run that React repeats, as in development, or that the next render
  // replaces is cancelled.
  useEffect(() => {
    if (debouncedInput === '' || debouncedInput !== inputValue || isChanging)
      return
    const quantity = getUpdatedQuantity(debouncedInput, item.quantity, pack)
    const timer = setTimeout(() => setQuantity(item.product, quantity, () => setInputValue(String(item.quantity))))
    return () => clearTimeout(timer)
  }, [debouncedInput, inputValue, isChanging, item.product, item.quantity, pack, setQuantity])

  return (
    <div className={`my-2 ${first ? "pb-4" : "py-4"} ${last ? "" : "border-b"}`}>
      <div className="items-center justify-between sm:flex">
        <div className="block items-center text-center sm:flex sm:text-start">
          <ProductLink className="mx-auto inline-block shrink-0 sm:me-6" code={item.product.code}>
            {item.product.image ? (
              <div className="relative size-40">
                <SizedImage image={item.product.image} sizes="160px" alt={productImageAlt(item.product)} />
              </div>
            ) : (
              <NoImage size={160} />
            )}
          </ProductLink>
          <div className="pt-2">
            <h3 className="mb-2 text-base leading-[1.2] font-medium">
              <ProductLink className="text-heading hover:text-primary" code={item.product.code}>
                {item.product.title}
              </ProductLink>
            </h3>
            <div className="text-sm"><span className="me-2 text-muted">Цена:</span>{item.product.price.toLocaleString('ru')}<small>&nbsp;руб</small></div>
            {item.discount > 0 && <div className="text-sm"><span className="me-2 text-muted">Скидка:</span>{item.discount_text}</div>}
            <div className="pt-2 text-lg text-accent"><span>{item.price.toLocaleString('ru')}</span><small>&nbsp;руб</small></div>
          </div>
        </div>
        <div className="mx-auto max-w-36 pt-2 text-center sm:mx-0 sm:pt-0 sm:ps-4 sm:text-start">
          <label className={labelClass} htmlFor={`quantity-${item.product.id}`}>Количество</label>
          <input
            className={inputClass()}
            id={`quantity-${item.product.id}`}
            type="number"
            min={pack}
            max="10000"
            step={pack}
            value={fieldValue}
            onChange={(e) => setInputValue(e.currentTarget.value)}
            onFocus={handleFocus}
            onBlur={handleBlur}
            onKeyDown={handleKeyDown} />
          {pack > 1 && <span className={formTextClass}>кратно {pack}</span>}
          <button className={buttonClass({ variant: 'link-danger', size: 'flush' })} type="button" onClick={() => removeItem(item.product)}>
            <IconCircleX size={16} stroke={1.5} className="me-2" />Удалить
          </button>
        </div>
      </div>
      {item.gifts?.map(gift => <CartGift gift={gift} key={gift.product.id} />)}
    </div>
  )
}
