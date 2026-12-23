export type Store = { count: number };

export const createStore = (count: number): Store => ({ count });
