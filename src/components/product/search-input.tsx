'use client'

import { useState, useMemo } from 'react'
import { useRouter } from 'next/navigation'
import { useQuery, keepPreviousData } from '@tanstack/react-query'

import { Autocomplete } from '@base-ui/react/autocomplete'
import { IconSearch } from '@tabler/icons-react'

import { inputClass } from '@/components/ui/form'
import NoImage from '@/components/product/no-image'
import SizedImage from '@/components/product/sized-image'
import { AutocompletePopup, AutocompleteStatus, AutocompleteGroup, AutocompleteItem, Highlighter } from '@/components/ui/autocomplete'

import { searchFilters } from '@/lib/catalog'
import { useDebounce } from '@/lib/debounce'
import { productKeys, loadProductSuggestions } from '@/lib/queries'
import { ProductSuggestions } from '@/lib/types'

const MIN_LENGTH = 3
const TYPING_PAUSE = 200  // ms without a new letter before the suggestions are asked for

type SuggestionItem =
  | { section: 'correction' | 'queries', label: string }
  | { section: 'products', label: string, product: ProductSuggestions['products'][number] }

interface SuggestionGroup {
  section: SuggestionItem['section']
  label?: string
  items: SuggestionItem[]
}

export default function ProductSearchInput({ mobile = false }: { mobile?: boolean }) {
  const [searchText, setSearchText] = useState('')
  const typedText = useDebounce(searchText, TYPING_PAUSE)

  const { data: suggestions, isLoading, isError } = useQuery({
    queryKey: productKeys.suggestions(typedText),
    queryFn: () => loadProductSuggestions(typedText, searchFilters),
    enabled: typedText.length >= MIN_LENGTH,
    placeholderData: keepPreviousData
  })

  const groups = useMemo(() => {
    if (!suggestions || searchText.length < MIN_LENGTH)
      return []

    const allGroups: SuggestionGroup[] = [
      {
        section: 'correction',
        items: suggestions.correction ? [{ section: 'correction', label: suggestions.correction }] : []
      },
      {
        section: 'queries',
        label: 'Часто ищут',
        items: suggestions.queries.map(query => ({ section: 'queries', label: query }))
      },
      {
        section: 'products',
        label: suggestions.partial ? 'Похожие товары' : 'Популярные товары',
        items: suggestions.products.map(product => ({ section: 'products', label: product.title, product }))
      },
    ]
    return allGroups.filter(group => group.items.length > 0)
  }, [suggestions, searchText])

  // what the suggestions are found by
  const understoodText = suggestions?.correction ?? searchText

  const router = useRouter()

  // the input also changes while moving through suggestions, only typing starts a new search
  const handleValueChange = (value: string, { reason }: Autocomplete.Root.ChangeEventDetails) => {
    if (reason === 'input-change' || reason === 'input-clear')
      setSearchText(value)
  }

  const message =
    searchText.length < MIN_LENGTH ? "Введите строку для поиска..." :
    groups.length > 0 ? null :
    isLoading || typedText !== searchText ? "Ищем..." :
    isError ? "Подсказки сейчас недоступны" : "Ничего не найдено"

  return (
    <form className="w-full" action="/search/">
      <Autocomplete.Root
        items={groups}
        mode="inline"
        itemToStringValue={(item) => item.label}
        onValueChange={handleValueChange}>
        <div className="relative">
          {mobile && <IconSearch size={16} stroke={1.5} className="absolute top-1/2 left-0 z-5 ms-4 -translate-y-1/2 text-muted" />}
          <Autocomplete.Input
            className={`${inputClass()} ${mobile ? 'ps-10' : 'pe-12'}`}
            name="text"
            placeholder="Поиск товаров" />
          {mobile ? (
            // Base UI adds a hidden input, without a submit button a form with two inputs isn't submitted by Enter
            <button className="sr-only" type="submit" tabIndex={-1} aria-hidden="true" />
          ) : (
            <button className="absolute top-1/2 right-0 me-4 -translate-y-1/2 p-0 text-muted" type="submit" aria-label="Найти">
              <IconSearch size={16} stroke={1.5} className="block" />
            </button>
          )}
        </div>
        <AutocompletePopup>
          {message && <AutocompleteStatus>{message}</AutocompleteStatus>}
          <Autocomplete.List>
            {(group: SuggestionGroup, index: number) => (
              <AutocompleteGroup key={group.section} label={group.label} items={group.items} separated={index > 0}>
                {(item) => item.section === 'products' ? (
                  <AutocompleteItem
                    key={`products:${item.product.id}`}
                    value={item}
                    onClick={() => router.push(`/products/${item.product.code}/`)}>
                    <div className="flex items-center gap-2">
                      <div className="relative size-16 shrink-0">
                        {/* the title next to it describes the product */}
                        {item.product.image ? <SizedImage image={item.product.image} sizes="64px" alt="" /> : <NoImage size={64} />}
                      </div>
                      <div className="flex min-w-0 flex-col">
                        <div className="line-clamp-2 whitespace-normal">
                          <Highlighter search={understoodText} matched={suggestions?.matched}>{item.product.title}</Highlighter>
                        </div>
                        {item.product.cost > 0 && (
                          <div>
                            {item.product.cost.toLocaleString('ru')}<small>&nbsp;руб</small>
                          </div>
                        )}
                      </div>
                    </div>
                  </AutocompleteItem>
                ) : (
                  <AutocompleteItem
                    key={`${item.section}:${item.label}`}
                    value={item}
                    onClick={() => router.push(`/search/?${new URLSearchParams({ text: item.label })}`)}>
                    {item.section === 'queries' && <IconSearch size={14} stroke={1.5} className="me-2 align-[-2px] text-muted" />}
                    <Highlighter search={understoodText} matched={suggestions?.matched}>{item.label}</Highlighter>
                  </AutocompleteItem>
                )}
              </AutocompleteGroup>
            )}
          </Autocomplete.List>
        </AutocompletePopup>
      </Autocomplete.Root>
    </form>
  )
}
