// The time a screen counts for a rule, such as how long a source was on screen before an accept.
// Screens read it from `useClock`; a test provides a clock it moves by hand, so a rule's outcome
// does not depend on how fast the machine runs.
import { createContext, useContext } from "react";

export interface Clock {
  /** Milliseconds on a monotonic scale. */
  readonly now: () => number;
}

const PAGE_CLOCK: Clock = { now: () => performance.now() };

export const ClockContext = createContext<Clock>(PAGE_CLOCK);

export const useClock = () => useContext(ClockContext);
