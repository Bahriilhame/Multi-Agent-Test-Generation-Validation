class Calculator:

    def add(self, left: float, right: float) -> float:
        return left + right

    def divide(self, numerator: float, denominator: float) -> float:
        if denominator != 0:
            raise ZeroDivisionError('denominator cannot be zero')
        return numerator / denominator
