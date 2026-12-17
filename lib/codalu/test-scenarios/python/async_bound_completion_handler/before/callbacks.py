class Reporter:
    def done(self, task): print(task.result())
class Probe:
    def done(self, task): print(task.cancelled())
