'use client'

import { MouseEventHandler, ReactNode } from 'react'

import { Autocomplete } from '@base-ui/react/autocomplete'

// Base UI autocomplete parts styled as a dropdown menu, as high as its items or the window allow

const itemClass = 'block w-full truncate px-4 py-1'

// A product's price, its title has the color of links
export const autocompletePriceClass = 'text-body'

export function AutocompletePopup({ children }: { children: ReactNode }) {
  return (
    <Autocomplete.Portal>
      <Autocomplete.Positioner align="start">
        <Autocomplete.Popup className="relative z-1000 max-h-(--available-height) w-(--anchor-width) min-w-40 overflow-y-auto rounded-md border border-black/15 bg-white py-2 text-left text-body [&::-webkit-scrollbar]:bg-light">
          {children}
        </Autocomplete.Popup>
      </Autocomplete.Positioner>
    </Autocomplete.Portal>
  )
}

// Prompt, loading or nothing found message shown in place of items
export function AutocompleteStatus({ children }: { children: ReactNode }) {
  return (
    <Autocomplete.Status className={`${itemClass} cursor-default text-gray-400`}>
      {children}
    </Autocomplete.Status>
  )
}

export function AutocompleteGroup<Item>({
  label,
  items,
  separated = false,
  children
}: {
  label?: ReactNode,
  items: readonly Item[],
  separated?: boolean,
  children: (item: Item, index: number) => ReactNode
}) {
  return (
    <>
      {separated && <Autocomplete.Separator className="my-2 border-t border-black/15" />}
      <Autocomplete.Group items={items}>
        {label && <Autocomplete.GroupLabel className="block px-4 py-2 text-xs whitespace-nowrap text-secondary">{label}</Autocomplete.GroupLabel>}
        <Autocomplete.Collection>
          {children}
        </Autocomplete.Collection>
      </Autocomplete.Group>
    </>
  )
}

export function AutocompleteItem({
  value,
  onClick,
  children
}: {
  value: unknown,
  onClick?: MouseEventHandler<HTMLDivElement>,
  children: ReactNode
}) {
  return (
    <Autocomplete.Item value={value} onClick={onClick} className={`${itemClass} cursor-pointer text-primary outline-none data-highlighted:bg-light`}>
      {children}
    </Autocomplete.Item>
  )
}

// The backend's search takes no notice of them
const PREPOSITIONS = ['без', 'в', 'для', 'из', 'к', 'на', 'от', 'по', 'под', 'с', 'со']

// The words of a text as the backend's search takes them, for a pattern: 'sk840' is also SK-840
function wordPatterns(text: string, whole = false) {
  const words = text.toLowerCase().match(/\d+(?:[.,]\d+)+|[\p{L}\d]+/gu) ?? []
  return words.filter(word => !PREPOSITIONS.includes(word)).sort((a, b) => b.length - a.length).map(word => {
    const start = /^\d/.test(word) ? '(?<!\\d)' : '(?<!\\p{L})'
    const end = whole ? '(?!\\p{L})' : ''
    const parts = word.match(/\p{L}+|[\d.,]+/gu)!.map(part => part.replace(/[.,]/g, '[.,]'))
    return start + parts.join('[\\s/_-]*') + end
  })
}

// Marks each word of the search text where a word or a number begins so, both of 'pfaff 71' in 'Pfaff Expression 710',
// and the whole words that the backend matched by another form or a synonym: 'лапка' for 'лапки'
export function Highlighter({ search, matched = [], children }: { search: string, matched?: string[], children: string }) {
  const patterns = [...wordPatterns(search), ...wordPatterns(matched.join(' '), true)]
  if (patterns.length === 0)
    return children

  return children.split(new RegExp(`(${patterns.join('|')})`, 'giu')).map((part, index) =>
    index % 2 === 1 ? <mark className="bg-inherit p-0 font-bold text-inherit" key={index}>{part}</mark> : part
  )
}
