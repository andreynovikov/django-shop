'use client'

import Link from 'next/link'
import Image from 'next/image'
import { useQuery } from '@tanstack/react-query'

import { IconShoppingCart, IconTrash } from '@tabler/icons-react'

import { LoadError } from '@/components/load-error'
import { ButtonLoading, PageLoading } from '@/components/loading'
import NoImage from '@/components/product/no-image'
import { buttonClass } from '@/components/ui/button'
import ProductPrice from '@/components/product/price'

import useBasket from '@/lib/basket'
import useFavorites from '@/lib/favorites'
import { useSession } from '@/lib/session'
import { productKeys, loadProducts } from '@/lib/queries'

// The favorites page, for anyone: the backend keeps an anonymous visitor's favorites in the session
export default function UserFavorites() {
  const { status } = useSession()
  const { addItem, addingProductId } = useBasket()
  const { favorites, unfavoritize, isLoaded, isLoading, error, refetch } = useFavorites()

  // A failed load keeps the products loaded before
  const { data: products, error: productsError, refetch: refetchProducts } = useQuery({
    queryKey: productKeys.list(1, 999, { id: favorites }, 'title'),
    queryFn: () => loadProducts(1, 999, { id: favorites }, 'title'),
    enabled: favorites.length > 0
  })

  if (isLoading)
    return <PageLoading />

  // without the list the page doesn't know whether there are favorites
  if (!isLoaded && error)
    return <LoadError error={error} retry={() => refetch()} />

  return (
    <>
      {status === 'unauthenticated' && (
        <p className="mb-6 text-muted">
          <Link href={`/login?callbackUrl=${encodeURIComponent('/favorites/')}`}>Войдите</Link>, чтобы отложенные товары
          сохранились в личном кабинете и были видны на других устройствах.
        </p>
      )}
      {favorites.length > 0 && products === undefined ? (
        productsError && <LoadError error={productsError} retry={() => refetchProducts()} />
      ) : favorites.length > 0 && products !== undefined ? (
        products.results.map((product, index) => (
          <div className={`mb-6 pb-4 sm:flex sm:justify-between sm:pb-2 lg:mt-6 ${index < products.results.length - 1 ? "border-b" : ""}`} key={product.id}>
            <div className="block text-center sm:flex sm:items-start sm:text-start">
              <Link className="mx-auto block w-40 shrink-0 sm:me-6" href={`/products/${product.code}`}>
                {product.image ? (
                  <div className="relative size-40">
                    <Image
                      src={product.image.src}
                      fill
                      style={{ objectFit: 'contain' }}
                      sizes="160px"
                      alt={`${product.whatis ? product.whatis + ' ' : ''}${product.title}`} />
                  </div>
                ) : (
                  <NoImage size={160} />
                )}
              </Link>
              <div className="pt-2">
                <h3 className="mb-2 text-base leading-[1.2] font-medium">
                  <Link className="text-heading hover:text-primary" href={`/products/${product.code}`}>
                    {product.title}
                  </Link>
                </h3>
                {(product.whatis || product.partnumber) && <div className="text-sm text-muted">{product.whatis} {product.partnumber}</div>}
                {product.sales_notes && <div className="text-ms text-info">{product.sales_notes}</div>}
                <div className="pt-2 text-lg text-accent"><ProductPrice product={product} /></div>
              </div>
            </div>
            <div className="mx-auto pt-2 text-center whitespace-nowrap sm:mx-0 sm:ps-4">
              {/* `variations` is the URL of the catalog page that lists the product's variants, as on the product cards */}
              {product.variations ? (
                <Link className={`${buttonClass({ variant: 'success', size: 'sm' })} me-2`} href={product.variations}>
                  Выбрать
                </Link>
              ) : product.enabled && product.instock > 0 && (
                <button className={`${buttonClass({ variant: 'success', size: 'sm' })} me-2`} type="button" onClick={() => addItem(product)} disabled={addingProductId === product.id}>
                  <IconShoppingCart size={14} stroke={1.5} className="me-1" />
                  Купить
                  {addingProductId === product.id && <ButtonLoading />}
                </button>
              )}
              <button className={buttonClass({ variant: 'outline-danger', size: 'sm' })} type="button" onClick={() => unfavoritize(product.id)}>
                <IconTrash size={14} stroke={1.5} className="me-2" />Удалить
              </button>
            </div>
          </div>
        ))
      ) : (
        <p className="mb-4 text-xl font-light">Здесь появятся ваши отложенные товары</p>
      )}
    </>
  )
}
