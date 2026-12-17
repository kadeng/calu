export interface Sender {
    /** Send one message to the selected channel. */
    send(message:string): void
}
export declare function install(sender: Sender): void
