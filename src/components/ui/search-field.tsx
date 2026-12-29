import { Autocomplete } from '@base-ui/react/autocomplete'
import { IconSearch } from '@tabler/icons-react'

import { inputClass } from './form'

// The search box's input with its submit button, inside an Autocomplete.Root: Singer's look with the API of
// cartzilla's. `mobile` is cartzilla's box of the phone header, Singer has one box for all screens.
export function SearchField({}: { mobile?: boolean }) {
  return (
    <div className="relative mt-2 flex">
      <Autocomplete.Input
        className={`${inputClass()} min-w-0 flex-1 rounded-e-none`}
        name="text"
        placeholder="Поиск" />
      <button className="-ms-px flex items-center rounded-e-md border bg-light px-3 py-1.5 text-body" type="submit" aria-label="Найти">
        <IconSearch />
      </button>
    </div>
  )
}
