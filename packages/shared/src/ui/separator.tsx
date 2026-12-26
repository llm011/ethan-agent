import { Separator as PrismSeparator } from "@llm011/prism-ui/react/separator"

import { cn } from "../lib/utils"

function Separator({
  className,
  orientation = "horizontal",
  ...props
}: React.ComponentProps<typeof PrismSeparator>) {
  return (
    <PrismSeparator
      data-slot="separator"
      orientation={orientation}
      className={(state) =>
        cn(
          "shrink-0 bg-border data-horizontal:h-px data-horizontal:w-full data-vertical:w-px data-vertical:self-stretch",
          typeof className === "function" ? className(state) : className
        )
      }
      {...props}
    />
  )
}

export { Separator }
