from unittest.mock import patch
def test_message():
    '''Check main.publish as a string in user-facing prose.'''
    # main.publish
    print("publish")
    with patch("main.publish") as stub:
        stub.return_value = "local"
