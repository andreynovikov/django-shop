import { SVGProps } from 'react'

// The Orion library's "Law" icon (scales), the comparison icon, which the sprite of svg-icon.tsx lacks
export default function LawOrionIcon(props: SVGProps<SVGSVGElement>) {
    return (
        // decorative: the link it is in has a label; the stroke's colour and width come from .svg-icon
        <svg {...props}
            aria-hidden="true"
            viewBox="0 0 64 64"
            xmlns="http://www.w3.org/2000/svg"
            xmlnsXlink="http://www.w3.org/1999/xlink"
        >
            <path
                d="M32 16v40m-10 0h20M28 12H12L2 32"
                data-name="layer2"
                fill="none"
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeMiterlimit="10" />
            <circle
                cx="32"
                cy="12"
                data-name="layer2"
                fill="none"
                r="4"
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeMiterlimit="10" />
            <path
                d="M12 12l10 20m14-20h16l10 20M52 12L42 32"
                data-name="layer2"
                fill="none"
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeMiterlimit="10" />
            <path
                d="M12 42a10 10 0 0 0 10-10H2a10 10 0 0 0 10 10zm40 0a10 10 0 0 1-10-10h20a10 10 0 0 1-10 10z"
                data-name="layer1"
                fill="none"
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeMiterlimit="10" />
        </svg>
    )
}
