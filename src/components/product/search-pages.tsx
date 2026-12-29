import Link from 'next/link'

import { IconChevronRight, IconMapPin } from '@tabler/icons-react'

import { navLinkClass } from '@/components/ui/nav'

import type { FoundPages, FoundStores } from '@/lib/types'
import { storefront } from '@/storefront'

export const categoryHref = (path: string) => `/catalog/${path}/`
export const storeHref = (id: number) => `/stores/${id}/`

// What a search finds of the pages that this storefront has, nothing when none is left
export function shownPages(pages?: FoundPages): FoundPages | undefined {
  const categories = pages?.categories ?? []
  const stores = storefront.stores ? pages?.stores : undefined
  const entries = storefront.blog && pages ? pages.entries : []
  return categories.length > 0 || stores || entries.length > 0 ? { categories, stores, entries } : undefined
}

// What is said of the stores found, and the link to the rest of them or to all, when not all are listed
export function describeStores({ count, results, city }: FoundStores) {
  const title = city && results.length === 0 ? `В городе ${city.name} наших магазинов нет` : 'Магазины'
  const more = results.length === 0 || count > results.length
  if (more && results.length > 0 && city?.id)
    return { title, all: { label: `Все магазины в городе ${city.name} (${count})`, href: `/stores/?city=${city.id}` } }
  return { title, all: more ? { label: 'Все магазины', href: '/stores/' } : undefined }
}

const noteClass = 'block text-xs text-muted'
// Categories and blog entries are a line or two each, next to their title, for the products to stay in sight
const rowClass = 'gap-x-4 gap-y-2 sm:grid sm:grid-cols-[6rem_1fr]'
const rowTitleClass = 'mb-2 text-sm font-medium text-heading sm:mb-0'

// Stores, categories and blog entries above the products that a search finds
export default function SearchPages({ pages: { categories, stores, entries } }: { pages: FoundPages }) {
  const { title, all } = stores ? describeStores(stores) : {}
  const isAmbiguous = (name: string) => categories.filter(category => category.name === name).length > 1

  return (
    <div className="mb-8 flex flex-col gap-5 border-b pt-6 pb-6 sm:pt-0">
      {stores && (
        <section>
          <h2 className="mb-3 text-h6">{title}</h2>
          {stores.results.length > 0 && (
            <ul className="grid gap-3 sm:grid-cols-2">
              {stores.results.map(({ id, name, city, address, address2, hours }) => (
                <li key={id}>
                  <Link className="block h-full rounded-lg border bg-white px-4 py-3 text-sm transition-shadow hover:shadow-md" href={storeHref(id)}>
                    <span className="flex gap-3">
                      <IconMapPin size={18} stroke={1.5} className="mt-0.5 shrink-0 text-primary" />
                      <span className="min-w-0">
                        <span className="block font-medium text-heading">{city}, {address}</span>
                        <span className={noteClass}>{[name, address2].filter(Boolean).join(', ')}</span>
                        {hours && <span className={noteClass}>{hours}</span>}
                      </span>
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          )}
          {all && (
            <Link className={`inline-flex items-center text-sm ${stores.results.length > 0 ? 'mt-3' : ''}`} href={all.href}>
              {all.label}<IconChevronRight size={16} stroke={1.5} />
            </Link>
          )}
        </section>
      )}
      {categories.length > 0 && (
        <section className={rowClass}>
          <h2 className={`${rowTitleClass} sm:pt-1`}>Категории</h2>
          <ul className="flex flex-wrap gap-2 text-sm">
            {categories.map(({ id, name, path, parents }) => (
              <li key={id}>
                <Link
                  className={`block rounded-md border px-3 py-1 hover:border-primary ${navLinkClass()}`}
                  href={categoryHref(path)}
                  title={[...parents, name].join(' / ')}>
                  {isAmbiguous(name) && parents.length > 0 && <span className="text-muted">{parents.at(-1)} / </span>}
                  {name}
                </Link>
              </li>
            ))}
          </ul>
        </section>
      )}
      {entries.length > 0 && (
        <section className={rowClass}>
          <h2 className={rowTitleClass}>В блоге</h2>
          <ul className="flex flex-col gap-1 text-sm">
            {entries.map(({ id, title, url }) => <li key={id}><Link href={url}>{title}</Link></li>)}
          </ul>
        </section>
      )}
    </div>
  )
}
