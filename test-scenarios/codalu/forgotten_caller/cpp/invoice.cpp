#include "pricing.h"

/// Returns one line of an invoice, with its price in euros.
std::string line(const PriceFormatter& prices, const std::string& item, double amount) {
    return item + ": " + prices.format(amount);
}
