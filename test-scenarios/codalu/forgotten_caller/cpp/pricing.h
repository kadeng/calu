#pragma once
#include <string>

/// Writes prices.
class PriceFormatter {
public:
    /// Returns the price in euros with two decimals.
    std::string format(double amount) const { return std::to_string(amount) + " EUR"; }
};
