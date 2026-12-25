package flow

class Node {
    fun visit() = 1
    val next: Node? = null
}

class Leaf {
    fun visit() = 2
}

class Tree(private val root: Node) {
    fun each(block: (Node) -> Unit) = block(root)
    fun edit(block: Node.(Leaf) -> Unit) = root.block(Leaf())
}

typealias Visitor = (Node) -> Unit

fun interface Watcher {
    fun seen(node: Node)
}

fun let(node: Node?) = node?.let { it.visit() }

fun named(node: Node) = node.also { n -> n.visit() }

fun items(nodes: List<Node>) = nodes.filter { it.next != null }.forEach { it.visit() }

fun leaves(leaves: List<Leaf>) = leaves.forEach { it.visit() }

fun pairs(nodes: Map<Leaf, Node>) = nodes.forEach { (leaf, node) -> node.visit() + leaf.hashCode() }

fun values(nodes: Map<Leaf, Node>) = nodes.values.map { it.visit() }

fun ownFunction(tree: Tree) = tree.each { it.visit() }

fun ownReceiver(tree: Tree) = tree.edit { leaf -> visit() + leaf.visit() }

fun innerIt(node: Node) = node.let { run { it.visit() } }

fun result(node: Node) = node.let { it.next }?.visit()

val visitor: Visitor = { it.visit() }

fun watcher() = Watcher { it.visit() }

fun loop(nodes: Array<Node>) { for (node in nodes) node.visit() }

fun unread(node: Leaf) = elsewhere(node) { it.visit() }

fun branches(leaf: Leaf?) = (leaf ?: Node()).hashCode()

fun chosen(first: Boolean) = (if (first) Node() else Node().next)!!.visit()
