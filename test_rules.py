from rules import *
def test_discount():
    assert quote("data", 10)["final_price"] == 40500
    assert quote("data", 40)["action"] == "escalate"
def test_opt_out():
    assert opted_out("STOP") and opted_out("Please don’t contact me")
    assert not opted_out("I can't stop thinking about this course")
def test_prices():
    assert safe_prices("It costs ₹45,000.") and not safe_prices("Only Rs 20000!")
