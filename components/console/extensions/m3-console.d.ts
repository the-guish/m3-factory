// The console's side of an extension's screen (docs/architecture/extensions.md, "Screens").
//
// A screen is an ES module of a pack's ui/, listed in its manifest.json. It exports mount:
//
//     import type { ConsoleHost } from "m3-console";
//
//     export function mount(root: HTMLElement, host: ConsoleHost) { ... }
//
// The console calls mount when a person opens the screen, with an empty element to draw in.
// mount may return a function, which the console calls when the person leaves the screen.
//
// The console's page allows no inline script and no inline style attribute: draw with DOM
// calls and the pack's own CSS files (manifest.json, "styles"), and set element.style from code.

declare module "m3-console" {
  /** neorc's form of a datetime input. */
  export interface NeorcDatetime {
    $datetime: string;
  }

  /** A run that the console started. */
  export interface StartedRun {
    run_id: string;
    flow: string;
    status: string;
    /** The run's page in neorc's UI, or null when the console knows no address of it. */
    run_url: string | null;
  }

  /** A task of neorc's, with its inputs, as the console reads it. */
  export interface NeorcTask {
    id: string;
    run_id: string;
    /** The run's page in neorc's UI, or null when the console knows no address of it. */
    run_url: string | null;
    flow: string | null;
    queue: string;
    /** The step's handler: for a task of an external queue, its text for the person. */
    handler: string;
    /** pending, running, succeeded, failed or cancelled. */
    status: string;
    created_at: string | null;
    /** The task's params, filled in, and its fixed params. */
    inputs: Record<string, unknown>;
  }

  /** The person signed in to the console. */
  export interface ConsoleUser {
    name: string;
    email: string;
  }

  /** A refusal of the console's server, or of neorc's manager through it. */
  export interface ConsoleError extends Error {
    /** The HTTP status; 0 when the console did not answer. */
    status: number;
    /** FastAPI's detail: a sentence, or a list of fields and what is wrong with each. */
    detail?: unknown;
  }

  export interface ConsoleHost {
    /** The screen, as its manifest lists it. */
    readonly screen: {
      readonly pack: string;
      readonly id: string;
      readonly title: string;
      /** The flows this screen may start. */
      readonly flows: readonly string[];
    };
    /**
     * Start a run of one of the screen's flows with its inputs. neorc's manager checks them
     * against the flow. Rejects with a ConsoleError.
     */
    startRun(flow: string, inputs: Record<string, unknown>): Promise<StartedRun>;
    /** A datetime input, in neorc's form. */
    datetime(when: Date | string | number): NeorcDatetime;
    /** A short message at the bottom of the page. */
    toast(message: string): void;
    /** A link to the run in neorc's UI, or null when there is none. */
    runLink(run: StartedRun): HTMLAnchorElement | null;
    /**
     * The query of the screen's route: My Queue opens a task's screen with `task`, the task's
     * id, as in `#/x/<pack>/<screen>?task=<id>`.
     */
    readonly params: Readonly<Record<string, string>>;
    /** The person signed in, or null when the console signs nobody in. */
    readonly user: ConsoleUser | null;
    /** A task with its inputs. Rejects with a ConsoleError, a 404 when neorc holds no such task. */
    task(id: string): Promise<NeorcTask>;
    /**
     * Complete a pending task of My Queue with its result, for the person signed in. neorc
     * checks the result against the task's form, when it has one. Rejects with a ConsoleError:
     * a 404 for a task off My Queue's queues, a 409 for one no longer pending.
     */
    completeTask(id: string, result: unknown): Promise<void>;
  }

  export type Unmount = () => void;

  /** What a screen's module exports. */
  export type Mount = (
    root: HTMLElement,
    host: ConsoleHost,
  ) => void | Unmount | Promise<void | Unmount>;
}
