import * as React from "react"
import { Dialog as PrismDialog } from "@llm011/prism-ui/react/dialog"
import { Dialog as DialogPrimitive } from "@base-ui/react/dialog"

import { cn } from "../lib/utils"
import { Button } from "./button"

type SlotProps = React.HTMLAttributes<HTMLElement> & { children?: React.ReactNode }

const Dialog = PrismDialog

function DialogTrigger({ ...props }: React.ComponentProps<typeof PrismDialog.Trigger>) {
  return <PrismDialog.Trigger data-slot="dialog-trigger" {...props} />
}

function DialogClose({ ...props }: React.ComponentProps<typeof PrismDialog.Close>) {
  return <PrismDialog.Close data-slot="dialog-close" {...props} />
}

// 保留旧导出：Ethan 内部 DialogContent 现在使用 Prism 的 Portal/Backdrop，
// 这两个组件仅用于历史组合/独立调用。
function DialogPortal({ ...props }: DialogPrimitive.Portal.Props) {
  return <DialogPrimitive.Portal data-slot="dialog-portal" {...props} />
}

function DialogOverlay({ className, ...props }: DialogPrimitive.Backdrop.Props) {
  return (
    <DialogPrimitive.Backdrop
      data-slot="dialog-overlay"
      className={cn(
        "fixed inset-0 isolate z-50 bg-black/10 duration-100 supports-backdrop-filter:backdrop-blur-xs data-open:animate-in data-open:fade-in-0 data-closed:animate-out data-closed:fade-out-0",
        className
      )}
      {...props}
    />
  )
}

interface FoundSlot {
  children?: React.ReactNode
  className?: string
}

/** 深度查找 Ethan 插槽；不穿过其它 Dialog 根/Portal，避免多弹窗串标题。 */
function findSlot(children: React.ReactNode, type: React.ComponentType): FoundSlot | undefined {
  let found: FoundSlot | undefined

  const visit = (nodes: React.ReactNode) => {
    if (found) return
    React.Children.forEach(nodes, (child) => {
      if (found || !React.isValidElement(child)) return
      if (child.type === type) {
        const props = child.props as { children?: React.ReactNode; className?: string }
        found = { children: props.children, className: props.className }
        return
      }
      if (child.type === Dialog || child.type === PrismDialog.Content) return
      visit((child.props as { children?: React.ReactNode }).children)
    })
  }

  visit(children)
  return found
}

function DialogTitle(_props: SlotProps) {
  return null
}

function DialogDescription(_props: SlotProps) {
  return null
}

function DialogHeader(_props: SlotProps) {
  return null
}

function DialogFooter({
  className,
  showCloseButton = false,
  children,
  ...props
}: React.ComponentProps<"div"> & {
  showCloseButton?: boolean
}) {
  return (
    <div
      data-slot="dialog-footer"
      className={cn(
        "-mx-4 -mb-4 flex flex-col-reverse gap-2 rounded-b-xl border-t bg-muted/50 p-4 sm:flex-row sm:justify-end",
        className
      )}
      {...props}
    >
      {children}
      {showCloseButton && (
        <PrismDialog.Close render={<Button variant="outline" />}>
          Close
        </PrismDialog.Close>
      )}
    </div>
  )
}

type DialogContentProps = Omit<
  React.ComponentProps<typeof PrismDialog.Content>,
  "title" | "description" | "footer" | "container"
> & {
  className?: string
  showCloseButton?: boolean
  onClick?: React.MouseEventHandler<HTMLElement>
  style?: React.CSSProperties
  "aria-label"?: string
  "aria-labelledby"?: string
}

const DIALOG_CONTENT_CLASS = cn(
  "ethan-dialog-popup z-50 flex w-[calc(100%-2rem)] max-w-[calc(100%-2rem)] flex-col gap-4 rounded-xl bg-popover p-4 text-sm text-popover-foreground ring-1 ring-foreground/10 duration-100 outline-none sm:max-w-sm data-open:animate-in data-open:fade-in-0 data-open:zoom-in-95 data-closed:animate-out data-closed:fade-out-0 data-closed:zoom-out-95"
)

function DialogContent({
  className,
  children,
  showCloseButton = true,
  onClick,
  style,
  "aria-label": ariaLabel,
  "aria-labelledby": ariaLabelledBy,
  ...props
}: DialogContentProps) {
  const [container] = React.useState<HTMLDivElement | null>(() => {
    if (typeof document === "undefined") return null
    const el = document.createElement("div")
    el.dataset.ethanPrismPortal = ""
    return el
  })

  const title = findSlot(children, DialogTitle)
  const description = findSlot(children, DialogDescription)
  const header = findSlot(children, DialogHeader)

  const contentClassName = cn(DIALOG_CONTENT_CLASS, className)
  const headerClass = header?.className ?? ""
  const titleClass = title?.className ?? ""
  const descriptionClass = description?.className ?? ""
  const classTokens = contentClassName.split(/\s+/).filter(Boolean)
  const flush = classTokens.includes("p-0")
  const hasTitle = Boolean(title?.children)
  const hasHeaderContent = hasTitle || Boolean(description?.children) || showCloseButton

  const latest = React.useRef<{
    contentClassName: string
    headerClass: string
    titleClass: string
    descriptionClass: string
    flush: boolean
    hasTitle: boolean
    showCloseButton: boolean
    hasHeaderContent: boolean
    ariaLabel?: string
    ariaLabelledBy?: string
    style?: React.CSSProperties
    onClick?: React.MouseEventHandler<HTMLElement>
  }>({
    contentClassName,
    headerClass,
    titleClass,
    descriptionClass,
    flush,
    hasTitle,
    showCloseButton,
    hasHeaderContent,
    ariaLabel,
    ariaLabelledBy,
    style,
    onClick,
  })
  latest.current = {
    contentClassName,
    headerClass,
    titleClass,
    descriptionClass,
    flush,
    hasTitle,
    showCloseButton,
    hasHeaderContent,
    ariaLabel,
    ariaLabelledBy,
    style,
    onClick,
  }

  const boundPopups = React.useRef(new WeakSet<HTMLElement>())

  const apply = React.useCallback(() => {
    if (!container) return
    const popup = container.querySelector<HTMLElement>(".prism-dialog-popup")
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
    popup.classList.add("eth-prism-dialog", ...nextClasses)
    popup.dataset.ethanClass = current.contentClassName
    popup.dataset.flush = current.flush ? "true" : "false"
    popup.setAttribute("role", "dialog")
    popup.setAttribute("aria-modal", "true")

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

    if (current.showCloseButton) delete popup.dataset.hideClose
    else popup.dataset.hideClose = ""

    const body = popup.querySelector<HTMLElement>(".prism-dialog__body")
    if (body) {
      body.classList.add("eth-dialog-body")
      body.dataset.slot = "dialog-body"
    }

    if (!current.hasTitle) {
      popup.removeAttribute("aria-labelledby")
      if (current.ariaLabel) popup.setAttribute("aria-label", current.ariaLabel)
      else if (current.ariaLabelledBy) popup.setAttribute("aria-labelledby", current.ariaLabelledBy)
      else popup.setAttribute("aria-label", "对话框")
    }

    const headerEl = popup.querySelector<HTMLElement>(".prism-dialog__header")
    if (headerEl) {
      const oldHeaderClasses = (headerEl.dataset.ethanClass ?? "")
        .split(/\s+/)
        .filter(Boolean)
      headerEl.classList.remove(...oldHeaderClasses)
      headerEl.classList.add(...current.headerClass.split(/\s+/).filter(Boolean))
      headerEl.dataset.ethanClass = current.headerClass
      headerEl.dataset.slot = "dialog-header"
      if (current.hasHeaderContent) delete headerEl.dataset.hideHeader
      else headerEl.dataset.hideHeader = ""
    }

    const titleEl = popup.querySelector<HTMLElement>(".prism-dialog__title")
    if (titleEl) {
      const oldTitleClasses = (titleEl.dataset.ethanClass ?? "")
        .split(/\s+/)
        .filter(Boolean)
      titleEl.classList.remove(...oldTitleClasses)
      titleEl.classList.add(...current.titleClass.split(/\s+/).filter(Boolean))
      titleEl.dataset.ethanClass = current.titleClass
      titleEl.dataset.slot = "dialog-title"
    }

    const descriptionEl = popup.querySelector<HTMLElement>(".prism-dialog__description")
    if (descriptionEl) {
      const oldDescriptionClasses = (descriptionEl.dataset.ethanClass ?? "")
        .split(/\s+/)
        .filter(Boolean)
      descriptionEl.classList.remove(...oldDescriptionClasses)
      descriptionEl.classList.add(
        ...current.descriptionClass.split(/\s+/).filter(Boolean)
      )
      descriptionEl.dataset.ethanClass = current.descriptionClass
      descriptionEl.dataset.slot = "dialog-description"
    }
  }, [container])

  React.useLayoutEffect(() => {
    if (!container) return
    if (!container.isConnected) document.body.appendChild(container)

    apply()
    const observer = new MutationObserver(apply)
    observer.observe(container, { childList: true, subtree: true })

    return () => {
      observer.disconnect()
      container.remove()
    }
  }, [container, apply])

  React.useLayoutEffect(() => {
    apply()
  })

  return (
    <PrismDialog.Content
      container={container ?? undefined}
      title={title?.children}
      description={description?.children}
      {...props}
    >
      {/* 同步携带 data-slot，保证 Portal 首帧和测试查询不依赖 effect 时序。 */}
      <div data-slot="dialog-content" className="contents">
        {children}
      </div>
    </PrismDialog.Content>
  )
}

export {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogOverlay,
  DialogPortal,
  DialogTitle,
  DialogTrigger,
}
