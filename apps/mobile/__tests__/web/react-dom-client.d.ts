// The two react-dom/client calls the web tests use (react-dom ships with the
// web build; its type package isn't a dependency).
declare module 'react-dom/client' {
  import type { ReactNode } from 'react';

  export interface Root {
    render(children: ReactNode): void;
    unmount(): void;
  }
  export function createRoot(container: Element): Root;
}
