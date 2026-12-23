import { Base, Middle as Parent, Unrelated, Replaced } from "./sinks"
import { Direct, Inherited, ToObject, ToReplaced } from "./sinks"
export class One extends Base { constructor() { super(new Direct()) } }
export class Two extends Parent { constructor() { super(new Inherited()) } }
export class Three extends Unrelated { constructor() { super(new ToObject()) } }
export class Four extends Replaced { constructor(own: any) { super(new ToReplaced(), own) } }
