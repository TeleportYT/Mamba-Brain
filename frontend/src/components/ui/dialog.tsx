"use client";
import * as React from "react";
import * as D from "@radix-ui/react-dialog";
import { X } from "lucide-react";
import { cn } from "@/lib/utils";

export const Dialog = D.Root;
export const DialogTrigger = D.Trigger;

export function DialogContent({ className, children, title, side }: {
  className?: string; children: React.ReactNode; title: string; side?: boolean;
}) {
  return (
    <D.Portal>
      <D.Overlay className="fixed inset-0 z-40 bg-black/60 backdrop-blur-sm" />
      <D.Content
        className={cn(
          "fixed z-50 border border-edge bg-panel shadow-2xl outline-none",
          side ? "right-0 top-0 h-full w-full max-w-2xl" : "left-1/2 top-1/2 max-h-[85vh] w-full max-w-2xl -translate-x-1/2 -translate-y-1/2 rounded-xl",
          className,
        )}
      >
        <div className="flex items-center justify-between border-b border-edge px-5 py-3">
          <D.Title className="text-sm font-semibold tracking-wide">{title}</D.Title>
          <D.Close className="text-muted hover:text-text"><X size={16} /></D.Close>
        </div>
        <D.Description className="sr-only">{title}</D.Description>
        <div className="max-h-[calc(85vh-3rem)] overflow-y-auto p-5 data-[side=true]:max-h-[calc(100vh-3rem)]" data-side={side}>
          {children}
        </div>
      </D.Content>
    </D.Portal>
  );
}
