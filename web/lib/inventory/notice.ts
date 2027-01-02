/** A notice after a change that left the plan behind asks for a recalculation. Once something else has recalculated, that request goes. */
export const recalculated = (notice: string | undefined): string | undefined => notice?.replace(/ Press Recalculate plan to [^.]*\./g, "");
