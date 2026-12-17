class Module:
    def __call__(self, x): ...
    def forward(self, x):
        '''Compute one output.'''
