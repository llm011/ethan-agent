import * as React from "react"
import { Drawer as PrismDrawer, type DrawerSize } from "@llm011/prism-ui/react/drawer"
import { Dialog as SheetPrimitive } from "@base-ui/react/dialog"

import { cn } from "../lib/utils"
import { Button } from "./button"
import { XIcon } from "lucide-react"

function Sheet({ ...props }: React.ComponentProps<typeof PrismDrawer>) {
  return <PrismDrawer {...props} />
}

function SheetTrigger({ ...props }: React.ComponentProps<typeof PrismDrawer.Trigger>) {
  return <PrismDrawer.Trigger data-slot="sheet-trigger" {...props} />
}

function SheetClose({ ...props }: React.ComponentProps<typeof PrismDrawer.Close>) {
  return <PrismDrawer.Close data-slot="sheet-close" {...props} />
}

function SheetPortal({ ...props }: SheetPrimitive.Portal.Props) {
  return <SheetPrimitive.Portal data-slot="sheet-portal" {...props} />
}

function SheetOverlay({ className, ...props }: SheetPrimitive.Backdrop.Props) {
  return (
    <SheetPrimitive.Backdrop
      data-slot="sheet-overlay"
      className={cn(
        "fixed inset-0 z-50 bg-black/10 transition-opacity duration-150 data-ending-style:opacity-0 data-starting-style:opacity-0 supports-backdrop-filter:backdrop-blur-xs",
        className
      )}
      {...props}
    />
  )
}

const SHEET_CONTENT_BASE_CLASS =
  "eth-prism-drawer flex flex-col gap-4 bg-popover bg-clip-padding text-sm text-popover-foreground shadow-lg outline-none"

type SheetContentProps = Omit<
  React.HTMLAttributes<HTMLElement>,
  "title"
> & {
  side?: "top" | "right" | "bottom" | "left"
  size?: DrawerSize
  showCloseButton?: boolean
  "aria-label"?: string
  "aria-labelledby"?: string
}

function resolvePrismTheme(): "dark" | "light" {
  if (typeof document === "undefined") return "light"
  return document.documentElement.classList.contains("dark") ? "dark" : "light"
}

function SheetContent({
  className,
  children,
  side = "right",
  size = "md",
  showCloseButton = true,
  style,
  onClick,
  "aria-label": ariaLabel,
  "aria-labelledby": ariaLabelledBy,
  ...restProps
}: SheetContentProps) {
  const [container] = React.useState<HTMLDivElement | null>(() => {
    if (typeof document === "undefined") return null
    const el = document.createElement("div")
    el.dataset.ethanPrismPortal = ""
    return el
  })

  const contentClassName = cn(SHEET_CONTENT_BASE_CLASS, className)

  const latest = React.useRef<{
    contentClassName: string
    side: "top" | "right" | "bottom" | "left"
    style?: React.CSSProperties
    onClick?: React.MouseEventHandler<HTMLElement>
    ariaLabel?: string
    ariaLabelledBy?: string
    restProps: Record<string, unknown>
  }>({
    contentClassName,
    side,
    style,
    onClick,
    ariaLabel,
    ariaLabelledBy,
    restProps,
  })
  latest.current = {
    contentClassName,
    side,
    style,
    onClick,
    ariaLabel,
    ariaLabelledBy,
    restProps,
  }

  const boundPopups = React.useRef(new WeakSet<HTMLElement>())

  const apply = React.useCallback(() => {
    if (!container) return
    const theme = resolvePrismTheme()
    const backdrop = container.querySelector<HTMLElement>(".prism-drawer-backdrop")
    if (backdrop) {
      backdrop.dataset.slot = "sheet-overlay"
      backdrop.dataset.prismTheme = theme
    }

    const popup = container.querySelector<HTMLElement>(".prism-drawer-popup")
    if (!popup) return

    if (!boundPopups.current.has(popup)) {
      boundPopups.current.add(popup)
      popup.addEventListener("click", (event) => {
        latest.current.onClick?.(event as unknown as React.MouseEvent<HTMLElement>)
      })
    }

    const current = latest.current
    const nextClasses = current.contentClassName.split(/\s+/).filter(Boolean)
    const oldClasses = (popup.dataset.ethanClass ?? "").split(/\s+/).filter(Boolean)
    popup.classList.remove(...oldClasses)
    popup.classList.add(...nextClasses)
    popup.dataset.ethanClass = current.contentClassName
    popup.dataset.slot = "sheet-content"
    popup.dataset.side = current.side
    popup.dataset.prismTheme = theme

    const camelToKebab = (key: string) =>
      key.replace(/[A-Z]/g, (letter) => `-${letter.toLowerCase()}`)
    const previousStyle = (popup.dataset.ethanStyle ?? "")
      .split(/\s*;\s*/)
      .filter(Boolean)
    for (const declaration of previousStyle) {
      const [key] = declaration.split(":")
      if (key) popup.style.removeProperty(camelToKebab(key.trim()))
    }
    if (current.style) {
      Object.assign(popup.style, current.style)
      popup.dataset.ethanStyle = Object.keys(current.style).join(";")
    } else {
      delete popup.dataset.ethanStyle
    }

    for (const [key, value] of Object.entries(current.restProps)) {
      if (value === undefined || value === null || typeof value === "function") continue
      if (key.startsWith("data-") || key.startsWith("aria-") || key === "id" || key === "role") {
        popup.setAttribute(key, String(value))
      }
    }

    if (current.ariaLabel) {
      popup.setAttribute("aria-label", current.ariaLabel)
    } else if (current.ariaLabelledBy) {
      popup.setAttribute("aria-labelledby", current.ariaLabelledBy)
    } else if (!popup.getAttribute("aria-labelledby") && !popup.getAttribute("aria-label")) {
      const hasTitle = Boolean(popup.querySelector("[data-slot='sheet-title'], .prism-drawer__title"))
      if (!hasTitle) popup.setAttribute("aria-label", "抽屉")
    }
  }, [container])

  React.useLayoutEffect(() => {
    if (!container) return
    if (!container.isConnected) document.body.appendChild(container)

    apply()
    const observer = new MutationObserver(apply)
    observer.observe(container, { childList: true, subtree: true })

    const themeObserver = new MutationObserver(apply)
    themeObserver.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["class"],
    })

    return () => {
      observer.disconnect()
      themeObserver.disconnect()
      container.remove()
    }
  }, [container, apply])

  React.useLayoutEffect(() => {
    apply()
  })

  return (
    <PrismDrawer.Content
      side={side}
      size={size}
      container={container ?? undefined}
      aria-label={ariaLabel}
    >
      {children}
      {showCloseButton && (
        <PrismDrawer.Close
          data-slot="sheet-close"
          render={
            <Button
              variant="ghost"
              className="absolute top-3 right-3 z-10"
              size="icon-sm"
            />
          }
        >
          <XIcon />
          <span className="sr-only">Close</span>
        </PrismDrawer.Close>
      )}
    </PrismDrawer.Content>
  )
}

function SheetHeader({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="sheet-header"
      className={cn("flex flex-col gap-0.5 p-4", className)}
      {...props}
    />
  )
}

function SheetFooter({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="sheet-footer"
      className={cn("mt-auto flex flex-col gap-2 p-4", className)}
      {...props}
    />
  )
}

function SheetTitle({
  className,
  ...props
}: React.ComponentProps<typeof PrismDrawer.Title>) {
  return (
    <PrismDrawer.Title
      data-slot="sheet-title"
      className={cn(
        "font-heading text-base font-medium text-foreground",
        className
      )}
      {...props}
    />
  )
}

function SheetDescription({
  className,
  ...props
}: React.ComponentProps<typeof PrismDrawer.Description>) {
  return (
    <PrismDrawer.Description
      data-slot="sheet-description"
      className={cn("text-sm text-muted-foreground", className)}
      {...props}
    />
  )
}

export {
  Sheet,
  SheetTrigger,
  SheetClose,
  SheetContent,
  SheetHeader,
  SheetFooter,
  SheetTitle,
  SheetDescription,
  SheetPortal,
  SheetOverlay,
}
