class Reporter:
    def done(self, task): print(task.exception())
class Probe:
    def done(self, task): print(task.cancelled())
