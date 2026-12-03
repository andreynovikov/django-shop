// Tailwind classes of Cartzilla's navigation links

// A gray link that turns primary on hover or when active (Cartzilla's .nav-link-style)
export function navLinkClass({ active = false, light = false }: { active?: boolean, light?: boolean } = {}) {
  if (light)
    return `transition-colors ${active ? 'text-white' : 'text-white/65 hover:text-white'}`
  return `transition-colors ${active ? 'text-primary' : 'text-gray-700 hover:text-primary'}`
}

// Cartzilla's tabs (Base UI Tabs.Tab): the active one is primary and underlined
export const tabClass = 'relative flex items-center px-5 py-3 font-medium text-gray-700 transition-colors hover:text-primary data-active:pointer-events-none data-active:text-primary before:absolute before:bottom-0 before:left-5 before:h-px before:w-[calc(100%-2.5rem)] before:transition-colors data-active:before:bg-primary'
