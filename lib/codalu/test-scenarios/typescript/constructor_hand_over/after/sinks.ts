export interface Sink { write(): void; close(): void }
export class Base { constructor(sink: Sink) {} }
export class Middle extends Base {}
export class Unrelated { constructor(value: object) {} }
export class Replaced extends Base { constructor(value: object, sink: Sink) { super(sink) } }
export class Direct { write() {} }
export class Inherited { write() {} }
export class ToObject { write() {} }
export class ToReplaced { write() {} }
