import { HTMLAttributes } from 'react'

// Dor Tak's placeholder for a missing product picture, an empty set sign, with the props of cartzilla's NoImage
export default function NoImage({ size = 160, block = false, className, ...props }: { size?: number, block?: boolean } & HTMLAttributes<HTMLSpanElement>) {
  const style = {
    width: size,
    height: size,
    padding: Math.floor(size / 4)
  }

  return (
    // a className is added to the placeholder's own classes, which keep its size
    <span {...props} className={`${block ? "mx-auto block" : "inline-block"} text-muted${className ? ` ${className}` : ""}`} style={style}>&#8709;</span>
  )
}
