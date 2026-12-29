import { Autocomplete } from '@base-ui/react/autocomplete'
import { IconSearch } from '@tabler/icons-react'

import { inputClass } from './form'

// The search box's input with its submit button, inside an Autocomplete.Root. The `mobile` one has its icon in front
// and no button.
export function SearchField({ mobile = false }: { mobile?: boolean }) {
  return (
    <div className="relative">
      {mobile && <IconSearch size={16} stroke={1.5} className="absolute top-1/2 left-0 z-5 ms-4 -translate-y-1/2 text-muted" />}
      <Autocomplete.Input
        className={`${inputClass()} ${mobile ? 'ps-10' : 'pe-12'}`}
        name="text"
        placeholder="Поиск" />
      {mobile ? (
        // Base UI adds a hidden input, without a submit button a form with two inputs isn't submitted by Enter
        <button className="sr-only" type="submit" tabIndex={-1} aria-hidden="true" />
      ) : (
        <button className="absolute top-1/2 right-0 me-4 -translate-y-1/2 p-0 text-muted" type="submit" aria-label="Найти">
          <IconSearch size={16} stroke={1.5} className="block" />
        </button>
      )}
    </div>
  )
}
