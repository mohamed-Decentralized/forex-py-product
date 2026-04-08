import random

class WinLossBot:
    def __init__(self, target_profit_percentage: float = 0.30):
        """
        target_profit_percentage: e.g. 0.30 means the platform aims to keep 30% of trading volume as profit,
        meaning users should win roughly 70% of the time (depending on payout ratios).
        """
        self.target_profit_percentage = target_profit_percentage
        
        # Track recent history (in a real app, this comes from the DB or Redis)
        self.recent_trades = [] # List of True (Win) and False (Loss)
        self.history_limit = 50

    def record_result(self, user_won: bool):
        self.recent_trades.append(user_won)
        if len(self.recent_trades) > self.history_limit:
            self.recent_trades.pop(0)

    def determine_outcome(self, trade_amount: float) -> bool:
        """
        Returns True if the system decides the user should WIN this trade.
        Returns False if the system decides the user should LOSE.
        Creates a natural probability bound between 5% and 95%.
        """
        if not self.recent_trades:
            # Default to slightly favorable for new platform to build trust
            return random.random() < 0.60
            
        current_win_rate = sum(self.recent_trades) / len(self.recent_trades)
        
        # If platform profit target is 30%, user win rate target might be ~70% 
        # (Assuming 1:1 payout. If payout is 80%, user win target needs to be lower).
        user_win_target = 1.0 - self.target_profit_percentage
        
        # Calculate dynamic probability adjustments
        base_probability = 0.50
        
        if current_win_rate > user_win_target:
            # Users are winning too much, decrease win probability
            base_probability -= 0.20
        else:
            # Users are losing too much, increase win probability
            base_probability += 0.20
            
        # Add randomness
        probability = base_probability + random.uniform(-0.10, 0.10)
        
        # Clamp between 5% and 95% 
        probability = max(0.05, min(0.95, probability))
        
        return random.random() < probability

# Singleton instance
bot = WinLossBot(target_profit_percentage=0.30)
