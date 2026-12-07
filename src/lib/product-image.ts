// The alt text of a product's image: what it is and its title, e.g. "Швейная машина Janome 1225s"
export function productImageAlt(product: { title: string, whatisit?: string, whatis?: string }) {
  return [product.whatisit || product.whatis, product.title].filter(Boolean).join(' ')
}
