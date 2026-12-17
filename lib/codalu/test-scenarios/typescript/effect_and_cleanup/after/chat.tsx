import { useEffect } from "./react"
import type { Room } from "./socket"
export function Chat({ room }: { room: Room }) {
    useEffect(() => {
        room.connect()
        return () => room.disconnect()
    }, [room])
    return null
}
export function ChatProps(props: { room: Room }) {
    useEffect(() => {
        props.room.connect()
        return () => props.room.disconnect()
    }, [props.room])
    return null
}
