import * as React from "react"
import { Button as PrismButton } from "@llm011/prism-ui/react/button"
import { cva, type VariantProps } from "class-variance-authority"

import { cn } from "../lib/utils"

const buttonVariants = cva(
  // Prism 自带 height/padding/gap/font-weight；保留 Ethan 的尺寸与焦点/按压行为，
  // 视觉变量由 prism-theme.css 桥接到 Ethan 主题 token。
  "group/button eth-prism-button inline-flex shrink-0 items-center justify-center rounded-lg border border-transparent bg-clip-padding text-sm font-medium whitespace-nowrap transition-all outline-none select-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 active:not-aria-[haspopup]:translate-y-px disabled:pointer-events-none disabled:opacity-50 aria-invalid:border-destructive aria-invalid:ring-3 aria-invalid:ring-destructive/20 dark:aria-invalid:border-destructive/50 dark:aria-invalid:ring-destructive/40 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
  {
    variants: {
      variant: {
        default: "bg-primary text-primary-foreground hover:bg-primary/80",
        outline:
          "border-border bg-background hover:bg-muted hover:text-foreground aria-expanded:bg-muted aria-expanded:text-foreground dark:border-input dark:bg-input/30 dark:hover:bg-input/50",
        secondary:
          "bg-secondary text-secondary-foreground hover:bg-[color-mix(in_oklch,var(--secondary),var(--foreground)_5%)] aria-expanded:bg-secondary aria-expanded:text-secondary-foreground",
        ghost:
          "bg-transparent hover:bg-muted hover:text-foreground aria-expanded:bg-muted aria-expanded:text-foreground dark:hover:bg-muted/50",
        destructive:
          "bg-destructive/10 text-destructive hover:bg-destructive/20 focus-visible:border-destructive/40 focus-visible:ring-destructive/20 dark:bg-destructive/20 dark:hover:bg-destructive/30 dark:focus-visible:ring-destructive/40",
        link: "bg-transparent text-primary underline-offset-4 hover:underline",
      },
      size: {
        default:
          "h-8 gap-1.5 px-2.5 has-data-[icon=inline-end]:pr-2 has-data-[icon=inline-start]:pl-2",
        xs: "h-6 gap-1 rounded-[min(var(--radius-md),10px)] px-2 text-xs in-data-[slot=button-group]:rounded-lg has-data-[icon=inline-end]:pr-1.5 has-data-[icon=inline-start]:pl-1.5 [&_svg:not([class*='size-'])]:size-3",
        sm: "h-7 gap-1 rounded-[min(var(--radius-md),12px)] px-2.5 text-[0.8rem] in-data-[slot=button-group]:rounded-lg has-data-[icon=inline-end]:pr-1.5 has-data-[icon=inline-start]:pl-1.5 [&_svg:not([class*='size-'])]:size-3.5",
        lg: "h-9 gap-1.5 px-2.5 has-data-[icon=inline-end]:pr-2 has-data-[icon=inline-start]:pl-2",
        icon: "size-8",
        "icon-xs":
          "size-6 rounded-[min(var(--radius-md),10px)] in-data-[slot=button-group]:rounded-lg [&_svg:not([class*='size-'])]:size-3",
        "icon-sm":
          "size-7 rounded-[min(var(--radius-md),12px)] in-data-[slot=button-group]:rounded-lg",
        "icon-lg": "size-9",
      },
    },
    defaultVariants: {
      variant: "default",
      size: "default",
    },
  }
)

/** Ethan 语义变体 → Prism 的三档视觉。未覆盖的填充/描边交给 Ethan Tailwind 类。 */
const PRISM_VARIANT: Record<
  NonNullable<VariantProps<typeof buttonVariants>["variant"]>,
  "primary" | "secondary" | "danger"
> = {
  default: "primary",
  outline: "secondary",
  secondary: "secondary",
  ghost: "secondary",
  destructive: "danger",
  link: "secondary",
}

type ButtonProps = Omit<React.ComponentProps<typeof PrismButton>, "variant" | "size"> &
  VariantProps<typeof buttonVariants>

const Button = React.forwardRef<
  React.ComponentRef<typeof PrismButton>,
  ButtonProps
>(function Button(
  {
    className,
    variant = "default",
    size = "default",
    ...props
  },
  ref,
) {
  const resolvedVariant = variant ?? "default"
  const prismSize =
    size === "lg" ? "lg" : size === "sm" || size === "xs" || size === "icon-sm" ? "sm" : "md"

  return (
    <PrismButton
      ref={ref}
      data-slot="button"
      data-ethan-variant={resolvedVariant}
      data-ethan-size={size ?? "default"}
      variant={PRISM_VARIANT[resolvedVariant]}
      size={prismSize}
      className={cn(buttonVariants({ variant: resolvedVariant, size, className }))}
      {...props}
    />
  )
})

export { Button, buttonVariants }
