import * as React from "react";
import { Slot } from "@radix-ui/react-slot";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const buttonVariants = cva(
  "inline-flex items-center justify-center gap-1.5 whitespace-nowrap rounded-md text-xs font-medium transition-colors disabled:opacity-50 disabled:pointer-events-none focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-accent",
  {
    variants: {
      variant: {
        default: "bg-accent text-[#0b1220] hover:bg-accent/90",
        outline: "border border-edge-2 bg-transparent hover:bg-panel-2 text-text",
        soft: "border border-edge-2 bg-panel-2 text-text hover:border-accent/60 hover:text-accent",
        ghost: "hover:bg-panel-2 text-muted hover:text-text",
        danger: "border border-crit/40 text-crit hover:bg-crit/10",
      },
      size: { default: "h-9 px-3.5 text-[13px]", sm: "h-7 px-2.5", icon: "h-8 w-8" },
    },
    defaultVariants: { variant: "default", size: "default" },
  },
);

export interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement>, VariantProps<typeof buttonVariants> {
  asChild?: boolean;
}

export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, asChild = false, ...props }, ref) => {
    const Comp = asChild ? Slot : "button";
    return <Comp className={cn(buttonVariants({ variant, size, className }))} ref={ref} {...props} />;
  },
);
Button.displayName = "Button";
