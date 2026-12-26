import * as React from "react"
import { useRender } from "@base-ui/react/use-render"
import { cva, type VariantProps } from "class-variance-authority"
import { Badge as PrismBadge } from "@llm011/prism-ui/react/badge"

import { cn } from "../lib/utils"

const badgeVariants = cva(
  "group/badge inline-flex h-5 w-fit shrink-0 items-center justify-center gap-1 overflow-hidden rounded-4xl border border-transparent px-2 py-0.5 text-xs font-medium whitespace-nowrap transition-all focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 has-data-[icon=inline-end]:pr-1.5 has-data-[icon=inline-start]:pl-1.5 aria-invalid:border-destructive aria-invalid:ring-destructive/20 dark:aria-invalid:ring-destructive/40 [&>svg]:pointer-events-none [&>svg]:size-3!",
  {
    variants: {
      variant: {
        default: "bg-primary text-primary-foreground [a]:hover:bg-primary/80",
        secondary:
          "bg-secondary text-secondary-foreground [a]:hover:bg-secondary/80",
        destructive:
          "bg-destructive/10 text-destructive focus-visible:ring-destructive/20 dark:bg-destructive/20 dark:focus-visible:ring-destructive/40 [a]:hover:bg-destructive/20",
        outline:
          "border-border text-foreground [a]:hover:bg-muted [a]:hover:text-muted-foreground",
        ghost:
          "hover:bg-muted hover:text-muted-foreground dark:hover:bg-muted/50",
        link: "text-primary underline-offset-4 hover:underline",
      },
    },
    defaultVariants: {
      variant: "default",
    },
  }
)

/** Ethan 语义变体 → Prism 的 `data-variant`（只作基础外观兜底，填充仍由 Tailwind 类接管）。 */
const PRISM_VARIANT: Record<
  NonNullable<VariantProps<typeof badgeVariants>["variant"]>,
  "primary" | "secondary" | "danger" | "outline"
> = {
  default: "primary",
  secondary: "secondary",
  destructive: "danger",
  outline: "outline",
  ghost: "secondary",
  link: "secondary",
}

type BadgeProps = useRender.ComponentProps<"span"> &
  VariantProps<typeof badgeVariants>

function Badge({
  className,
  variant = "default",
  render,
  ...props
}: BadgeProps) {
  const resolvedVariant = variant ?? "default"
  const prismVariant = PRISM_VARIANT[resolvedVariant]

  // `render` 分支保留 Base UI 的 useRender 能力（如 `<Badge render={<a />}>`），
  // 否则走 Prism Badge 的 span，共享 `.prism-badge` 视觉基线。
  if (render !== undefined) {
    return useRender({
      defaultTagName: "span",
      props: {
        ...props,
        "data-slot": "badge",
        "data-ethan-variant": resolvedVariant,
        "data-variant": prismVariant,
        className: cn(
          "prism-badge prism-root",
          badgeVariants({ variant: resolvedVariant }),
          className
        ),
      } as Record<string, unknown>,
      render,
    })
  }

  return (
    <PrismBadge
      variant={prismVariant}
      data-slot="badge"
      data-ethan-variant={resolvedVariant}
      className={cn(badgeVariants({ variant: resolvedVariant }), className)}
      {...(props as React.ComponentProps<typeof PrismBadge>)}
    />
  )
}

export { Badge, badgeVariants }
