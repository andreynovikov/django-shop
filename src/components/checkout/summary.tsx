import NoImage from '@/components/product/no-image'
import SizedImage from '@/components/product/sized-image'
import ProductLink from '@/components/product/product-link'
import { widgetProductMetaClass, widgetProductTitleClass, widgetTitleClass } from '@/components/ui/widget'

import { productImageAlt } from '@/lib/product-image'
import { Order } from '@/lib/types'

// The order beside each checkout step: its items and total, without a promo code
export function OrderSummary({ order }: { order: Order }) {
  return (
    <aside className="pt-6 lg:pt-0 xl:ps-8">
      <div className="rounded-lg bg-white p-6 shadow-lg lg:ms-auto">
        <div className="py-2 xl:px-2">
          <div className="mb-4">
            <h2 className={`${widgetTitleClass} text-center`}>Заказ №{order.id}</h2>
            {order.items.map((item, index) => (
              <div className={`flex items-center border-b ${index === 0 ? "pb-4" : "py-4"}`} key={item.product.id}>
                <ProductLink className="relative block size-16 shrink-0" code={item.product.code}>
                  {item.product.image ? (
                    <SizedImage image={item.product.image} sizes="64px" loading="lazy" alt={productImageAlt(item.product)} />
                  ) : (
                    <NoImage size={64} />
                  )}
                </ProductLink>
                <div className="ps-2">
                  <h3 className={`mb-1 ${widgetProductTitleClass}`}>
                    <ProductLink code={item.product.code}>
                      {item.product.title}
                    </ProductLink>
                  </h3>
                  <div className={widgetProductMetaClass}>
                    <span className="me-2 text-accent">{item.cost.toLocaleString('ru')}<small>&nbsp;руб</small></span>
                    <span className="text-muted">x {item.quantity}</span>
                  </div>
                </div>
              </div>
            ))}
          </div>
          {order.delivery_price > 0 && (
            <div className="flex justify-between text-sm">
              <span>Доставка:</span>
              <span>{order.delivery_price.toLocaleString('ru')}<small>&nbsp;руб</small></span>
            </div>
          )}
          <h3 className="my-6 text-center text-h3 font-normal">
            {order.total.toLocaleString('ru')}<small>&nbsp;руб</small>
          </h3>
          <p className="mb-0 text-center text-xs text-muted">Стоимость доставки сообщит менеджер</p>
        </div>
      </div>
    </aside>
  )
}
