import {
  createParser,
  createLoader,
  createSerializer,
  parseAsArrayOf,
  parseAsBoolean,
  parseAsInteger,
  parseAsNativeArrayOf,
  parseAsString,
  inferParserType,
  createSearchParamsCache,
} from 'nuqs/server'

const parseAsBooleanExtended = createParser({
  parse(value) {
    // Treat an empty string (?flag) or "true" (?flag=true) or "1" (?flag=1) as true
    if (value === '' || value === 'true' || value === '1') return true
    if (value === 'false' || value === '0') return false
    return null
  },
  serialize(value) {
    return value ? 'true' : 'false'
  }
})

// Lowest and highest price, cost=1000-5000. The backend refuses a range without both bounds, so a query
// that has only one, e.g. from a cut link, leaves the price unset.
const parseAsPriceRange = createParser({
  parse(value) {
    const match = /^(\d+)-(\d+)$/.exec(value)
    return match === null ? null : [Number(match[1]), Number(match[2])]
  },
  serialize: (value: number[]) => value.join('-'),
  eq: (a, b) => a.length === b.length && a.every((bound, index) => bound === b[index]),
})

export const advertSearchParams = {
  category: parseAsInteger,
  places: parseAsNativeArrayOf(parseAsString),
}

export const advertSearchParamsSerializer = createSerializer(advertSearchParams)

export const blogEntrySearchParams = {
  page: parseAsInteger.withDefault(1),
  categories: parseAsInteger,
  tags: parseAsString,
}

export type BlogSearchParamsType = Partial<inferParserType<typeof blogEntrySearchParams>>
export const blogEntrySearchParamsSerializer = createSerializer(blogEntrySearchParams)

export const categorySearchParams = {
  feed: parseAsBoolean,
}

export type CategorySearchParamsType = Partial<inferParserType<typeof categorySearchParams>>
export const categorySearchParamsSerializer = createSerializer(categorySearchParams)

export const comparisonSearchParams = {
  kind: parseAsInteger,
}

export const comparisonSearchParamsSerializer = createSerializer(comparisonSearchParams)

export const kindSearchParams = {
  product: parseAsNativeArrayOf(parseAsInteger),
}

export type KindSearchParamsType = Partial<inferParserType<typeof kindSearchParams>>
export const kindSearchParamsSerializer = createSerializer(kindSearchParams)

export const productSearchParams = {
  id: parseAsNativeArrayOf(parseAsInteger),
  text: parseAsString,
  title: parseAsString,
  instock: parseAsInteger,  // 1 for products in stock, 0 for those out of stock
  categories: parseAsInteger,  // products right in the category; the list then brings the facets of its filters
  in_category: parseAsNativeArrayOf(parseAsInteger),  // products in the categories or their active subcategories
  variations: parseAsString,  // an empty value finds the products without variations
  enabled: parseAsBoolean,
  show_on_sw: parseAsBoolean,
  isnew: parseAsBoolean,
  gift: parseAsBoolean,
  recomended: parseAsBoolean,
  firstpage: parseAsBoolean,
  price: parseAsPriceRange,  // list price; the storefronts filter by cost
  cost: parseAsPriceRange,  // the price that the site shows, discounts taken off
  kind: parseAsNativeArrayOf(parseAsInteger),
  manufacturer: parseAsNativeArrayOf(parseAsInteger),

  // Sewing machine attributes that categories offer as filters: sm_power and sm_stitchquantity find greater values
  sm_alphabet_bool: parseAsBoolean,
  sm_autobuttonhole_bool: parseAsBoolean,
  sm_dualtransporter_bool: parseAsBoolean,
  sm_threader_bool: parseAsBoolean,
  sm_power: parseAsInteger,
  sm_stitchquantity: parseAsInteger,
  sm_shuttletype: parseAsString,

  page: parseAsInteger.withDefault(1),
  page_size: parseAsInteger,
  ordering: parseAsString,
}

export type ProductSearchParamsType = Partial<inferParserType<typeof productSearchParams>>
export const productSearchParamsSerializer = createSerializer(productSearchParams)
export const productSearchParamsLoader = createLoader(productSearchParams)

// What the list brings of each product, rather than which products. Not among productSearchParams, which the catalog
// reads from its address: there fields would leave the product cards without their fields, and for_xml or ta would
// put feed records or bare titles in their place.
export const productFormatSerializer = createSerializer({
  fields: parseAsArrayOf(parseAsString),  // only these fields of each product, fields=id,code
  for_xml: parseAsBoolean,  // the products as the feeds need them, see app/xml
  ta: parseAsInteger,  // any value: the products' titles, for typeahead, instead of the products
})

export const orderSearchParams = {
  page: parseAsInteger.withDefault(1),
  filter: parseAsString,
  site: parseAsInteger,
}

export const orderSearchParamsSerializer = createSerializer(orderSearchParams)

export const salesActionProductsSearchParams = {
  page: parseAsInteger.withDefault(1),
  page_size: parseAsInteger,
}

export const salesActionProductsSearchParamsSerializer = createSerializer(salesActionProductsSearchParams)

export const storeSearchParams = {
  marketplace: parseAsBooleanExtended,
  lottery: parseAsBooleanExtended,
}

export type StoreSearchParamsType = Partial<inferParserType<typeof storeSearchParams>>
export const storeSearchParamsSerializer = createSerializer(storeSearchParams)
// The page also takes the city to open, the backend has no such parameter
export const storeSearchParamsCache = createSearchParamsCache({ ...storeSearchParams, city: parseAsInteger })
export const storeSearchParamsLoader = createLoader(storeSearchParams)
