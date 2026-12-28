import * as React from "react"
import { Tooltip as PrismTooltip } from "@llm011/prism-ui/react/tooltip"

import { cn } from "../lib/utils"

type TooltipProps = React.ComponentProps<typeof PrismTooltip.Root>

function TooltipProvider({
  delay = 0,
  ...props
}: React.ComponentProps<typeof PrismTooltip.Provider>) {
  return (
    <PrismTooltip.Provider
      data-slot="tooltip-provider"
      delay={delay}
      {...props}
    />
  )
}

function Tooltip({ ...props }: TooltipProps) {
  return <PrismTooltip.Root data-slot="tooltip" {...props} />
}

function TooltipTrigger({
  ...props
}: React.ComponentProps<typeof PrismTooltip.Trigger>) {
  return <PrismTooltip.Trigger data-slot="tooltip-trigger" {...props} />
}

type TooltipContentProps = React.ComponentProps<typeof PrismTooltip.Content>

function TooltipContent({
  className,
  side = "top",
  sideOffset = 4,
  align = "center",
  alignOffset = 0,
  arrow = true,
  ...props
}: TooltipContentProps) {
  return (
    <PrismTooltip.Content
      data-slot="tooltip-content"
      side={side}
      sideOffset={sideOffset}
      align={align}
      alignOffset={alignOffset}
      positionerClassName="eth-prism-tooltip-positioner"
      arrow={arrow}
      className={cn(
        "eth-prism-tooltip z-50 inline-flex w-fit max-w-xs items-center gap-1.5 rounded-md bg-foreground px-3 py-1.5 text-xs text-background whitespace-normal break-words has-data-[slot=kbd]:pr-1.5 data-[side=bottom]:slide-in-from-top-2 data-[side=inline-end]:slide-in-from-left-2 data-[side=inline-start]:slide-in-from-right-2 data-[side=left]:slide-in-from-right-2 data-[side=right]:slide-in-from-left-2 data-[side=top]:slide-in-from-bottom-2 data-[state=delayed-open]:animate-in data-[state=delayed-open]:fade-in-0 data-[state=delayed-open]:zoom-in-95 data-open:animate-in data-open:fade-in-0 data-open:zoom-in-95 data-closed:animate-out data-closed:fade-out-0 data-closed:zoom-out-95 **:data-[slot=kbd]:relative **:data-[slot=kbd]:isolate **:data-[slot=kbd]:z-50 **:data-[slot=kbd]:rounded-sm",
        className
      )}
      {...props}
    />
  )
}

export { Tooltip, TooltipTrigger, TooltipContent, TooltipProvider }
