import { createContext } from 'react';

/**
 * True where no pharmacovigilance decision is offered: on the screen of an ingredient of the product watch lane
 * (ingredient.lane = 'watch', migration 0117), whose notices, papers and label changes take no decision (the
 * database refuses one), and while the ingredient's lane is still being read.
 */
export const WatchLane = createContext(false);
