interface Task {
    /** Finish this task synchronously. */
    run(): void
}
class Upload { run() { return 1 } }
class Preview { run() { return 2 } }
class Queue {
    constructor(private job: Task) {}
    tick() { this.job.run() }
}
export function makeQueue() { return new Queue(new Preview()) }
