export function plain(target: unknown, name: string): void {}
export function factory(): ClassDecorator { return () => {}; }
export function mk(): { dec: any } { return { dec: plain }; }
